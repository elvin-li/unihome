#![allow(unused_imports)]
use crate::py_util::{maybe_allow_threads, serde_val_to_py, BytesLike, GIL_RELEASE_MIN_BYTES};
use protocols_core::esphome_frame::EsphomeStreamCodec;
use protocols_core::mips_wire::{pack_mips_message, unpack_mips_message};
use protocols_core::mqtt_wire::MqttStreamDecoder;
use protocols_core::prop_diff::PropDiffCache;
use protocols_core::route_stats::RouteLatencyTable;
use protocols_core::unihome_link::{
    encode_frame as rust_link_encode_frame, try_decode_frame as rust_link_try_decode_frame,
    LinkVal, MAX_DEPTH as LINK_MAX_DEPTH, MAX_FRAME as LINK_MAX_FRAME, MAX_ITEMS as LINK_MAX_ITEMS,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{
    PyBool, PyByteArray, PyBytes, PyDict, PyFloat, PyInt, PyList, PyMemoryView, PyString, PyTuple,
};
use std::sync::Mutex;

#[pyclass(name = "EsphomeStreamCodec")]
pub struct PyEsphomeStreamCodec {
    inner: Mutex<EsphomeStreamCodec>,
}

#[pyclass(name = "MqttStreamDecoder")]
pub struct PyMqttStreamDecoder {
    inner: Mutex<MqttStreamDecoder>,
}

#[pyclass(name = "PropDiffCache")]
pub struct PyPropDiffCache {
    inner: Mutex<PropDiffCache>,
}

#[pyclass(name = "RouteLatencyTable")]
pub struct PyRouteLatencyTable {
    inner: Mutex<RouteLatencyTable>,
}

struct LinkDecoderState {
    buf: Vec<u8>,
    pos: usize,
    max_frame: usize,
}

#[pyclass(name = "LinkFrameDecoder")]
pub struct PyLinkFrameDecoder {
    state: Mutex<LinkDecoderState>,
}

#[pyclass(name = "LinkRawFrameDecoder")]
pub struct PyLinkRawFrameDecoder {
    state: Mutex<LinkDecoderState>,
}

#[pymethods]
impl PyEsphomeStreamCodec {
    #[new]
    #[pyo3(signature = (use_noise = false))]
    pub fn new(use_noise: bool) -> Self {
        Self {
            inner: Mutex::new(EsphomeStreamCodec::new(use_noise)),
        }
    }

    pub fn is_noise(&self) -> bool {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).is_noise()
    }

    pub fn is_ready(&self) -> bool {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).is_ready()
    }

    pub fn start_handshake<'py>(
        &self,
        py: Python<'py>,
        psk_b64_or_raw: &str,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let out = self
            .inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .start_handshake(psk_b64_or_raw)
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &out))
    }

    pub fn complete_handshake(&self, py: Python<'_>, chunk: BytesLike) -> PyResult<bool> {
        maybe_allow_threads!(
            py,
            chunk.len(),
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .complete_handshake(&chunk)
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))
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
        for (msg_type, payload) in frames {
            out.append((msg_type, PyBytes::new_bound(py, &payload)))?;
        }
        Ok(out)
    }

    pub fn encode_frame<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] msg_type: u32,
        payload: BytesLike,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let wire = maybe_allow_threads!(
            py,
            payload.len(),
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .encode_frame(msg_type, &payload)
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &wire))
    }
}

#[pymethods]
impl PyMqttStreamDecoder {
    #[new]
    #[pyo3(signature = (max_packet = 1048576))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_packet: usize,
    ) -> Self {
        Self {
            inner: Mutex::new(MqttStreamDecoder::new(max_packet)),
        }
    }

    #[pyo3(signature = (chunk, protocol_version, drop_malformed_publish = false))]
    pub fn feed_bytes<'py>(
        &self,
        py: Python<'py>,
        chunk: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] protocol_version: u8,
        drop_malformed_publish: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        let frames = maybe_allow_threads!(
            py,
            chunk.len(),
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .feed_bytes_with_opts(&chunk, protocol_version, drop_malformed_publish)
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        let out = PyList::empty_bound(py);
        let empty_raw = PyBytes::new_bound(py, b"");
        for frame in frames {
            let raw_rem = if frame.packet_type == 3 {
                empty_raw.clone()
            } else {
                PyBytes::new_bound(py, &frame.raw_remaining)
            };
            out.append((
                frame.packet_type,
                frame.flags,
                frame.topic,
                frame.packet_id,
                PyBytes::new_bound(py, &frame.payload),
                raw_rem,
            ))?;
        }
        Ok(out)
    }
}

#[pyfunction]
#[pyo3(signature = (msg_id, payload, reply_topic = None, version = "local"))]
pub fn mips_pack<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] msg_id: u32,
    payload: BytesLike,
    reply_topic: Option<&str>,
    version: &str,
) -> Bound<'py, PyBytes> {
    let out = maybe_allow_threads!(
        py,
        payload.len(),
        pack_mips_message(msg_id, &payload, reply_topic, version)
    );
    PyBytes::new_bound(py, &out)
}

#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn mips_unpack<'py>(
    py: Python<'py>,
    data: BytesLike,
) -> PyResult<Option<(u32, String, Option<String>, Bound<'py, PyBytes>)>> {
    let parsed = maybe_allow_threads!(py, data.len(), unpack_mips_message(&data));
    Ok(parsed.map(|m| {
        (
            m.msg_id,
            m.version,
            m.reply_topic,
            PyBytes::new_bound(py, &m.payload),
        )
    }))
}

#[pymethods]
impl PyPropDiffCache {
    #[new]
    #[pyo3(signature = (max_entries = 32768))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_entries: usize,
    ) -> Self {
        Self {
            inner: Mutex::new(PropDiffCache::new(max_entries)),
        }
    }

    #[allow(clippy::type_complexity)]
    pub fn filter_properties_changed_json(
        &self,
        py: Python<'_>,
        json_bytes: BytesLike,
    ) -> PyResult<(Vec<(String, i32, i32, String, i32)>, usize)> {
        let (items, total_seen) = maybe_allow_threads!(
            py,
            json_bytes.len(),
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .filter_properties_changed_json(&json_bytes)
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        let out = items
            .into_iter()
            .map(|p| (p.did, p.siid, p.piid, p.value_json, p.code))
            .collect();
        Ok((out, total_seen))
    }

    pub fn filter_mqtt_props_bytes<'py>(
        &self,
        py: Python<'py>,
        raw: BytesLike,
    ) -> PyResult<Bound<'py, PyList>> {
        let items = maybe_allow_threads!(
            py,
            raw.len(),
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .filter_mqtt_props_bytes(&raw)
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        let out = PyList::empty_bound(py);
        for (did, siid, piid, val) in items {
            let py_val = serde_val_to_py(py, &val)?;
            out.append((did, siid, piid, py_val))?;
        }
        Ok(out)
    }

    pub fn filter_mips_props_bytes<'py>(
        &self,
        py: Python<'py>,
        raw: BytesLike,
    ) -> PyResult<Bound<'py, PyList>> {
        let items = maybe_allow_threads!(
            py,
            raw.len(),
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .filter_mips_props_bytes(&raw)
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        let out = PyList::empty_bound(py);
        for (did, siid, piid, val) in items {
            let py_val = serde_val_to_py(py, &val)?;
            out.append((did, siid, piid, py_val))?;
        }
        Ok(out)
    }

    pub fn check_and_update(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] siid: i32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] piid: i32,
        val_repr: &str,
    ) -> bool {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .check_and_update(did, siid, piid, val_repr)
    }

    pub fn check_and_update_py(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] siid: i32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] piid: i32,
        val: &Bound<'_, PyAny>,
    ) -> PyResult<bool> {
        let hash_opt = py_scalar_fnv1a64(val)?;
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let Some(h) = hash_opt else {
            guard.invalidate_key(did, siid, piid);
            return Ok(true);
        };
        Ok(guard.check_and_update_hash(did, siid, piid, h))
    }

    pub fn invalidate_device(&self, did: &str) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .invalidate_device(did);
    }

    pub fn invalidate_key(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] siid: i32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] piid: i32,
    ) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .invalidate_key(did, siid, piid);
    }

    pub fn clear(&self) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clear();
    }

    pub fn stats(&self) -> (u64, u64, usize) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).stats()
    }
}

#[pymethods]
impl PyRouteLatencyTable {
    #[new]
    #[pyo3(signature = (max_series = 4096))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_series: usize,
    ) -> Self {
        Self {
            inner: Mutex::new(RouteLatencyTable::new(max_series)),
        }
    }

    pub fn record(
        &self,
        path: &str,
        scope: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] op: u8,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] rtt_us: u32,
        ok: bool,
    ) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record(path, scope, op, rtt_us, ok);
    }

    pub fn quantiles(
        &self,
        path: &str,
        scope: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] op: u8,
    ) -> Option<(u32, u32, u32, usize, f64)> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .quantiles(path, scope, op)
    }

    pub fn record_4level(
        &self,
        path: &str,
        did: &str,
        model: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] op: u8,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] rtt_us: u32,
        ok: bool,
    ) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record_4level(path, did, model, op, rtt_us, ok);
    }

    pub fn score_4level(
        &self,
        path: &str,
        did: &str,
        model: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] op: u8,
    ) -> Option<(u32, u32, u32, usize, f64)> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .score_4level(path, did, model, op)
    }

    pub fn reset_path(&self, path: &str) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .reset_path(path);
    }

    pub fn series_count(&self) -> usize {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .series_count()
    }

    pub fn clear(&self) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clear();
    }
}

use crate::py_util::{fnv1a64_update as fnv1a_update, FNV1A64_INIT};

fn py_scalar_fnv1a64(val: &Bound<'_, PyAny>) -> PyResult<Option<u64>> {
    const INIT: u64 = FNV1A64_INIT;
    if val.is_none() {
        return Ok(Some(fnv1a_update(INIT, &[0x00])));
    }
    if val.is_instance_of::<PyBool>() {
        let b = val.extract::<bool>()?;
        return Ok(Some(fnv1a_update(INIT, &[0x01, u8::from(b)])));
    }
    if val.is_instance_of::<PyInt>() {
        if let Ok(iv) = val.extract::<i64>() {
            let mut h = fnv1a_update(INIT, &[0x02]);
            h = fnv1a_update(h, &iv.to_le_bytes());
            return Ok(Some(h));
        }
        if let Ok(iv128) = val.extract::<i128>() {
            let mut h = fnv1a_update(INIT, &[0x03]);
            h = fnv1a_update(h, &iv128.to_le_bytes());
            return Ok(Some(h));
        }
        let s = val.str()?;
        let lossy = s.to_string_lossy();
        let mut h = fnv1a_update(INIT, &[0x04]);
        h = fnv1a_update(h, lossy.as_bytes());
        return Ok(Some(h));
    }
    if val.is_instance_of::<PyFloat>() {
        let mut fv = val.extract::<f64>()?;
        if fv == 0.0 {
            fv = 0.0;
        } else if fv.is_nan() {
            fv = f64::NAN;
        }
        let mut h = fnv1a_update(INIT, &[0x05]);
        h = fnv1a_update(h, &fv.to_bits().to_le_bytes());
        return Ok(Some(h));
    }
    if val.is_instance_of::<PyString>() {
        let s = val.downcast::<PyString>()?.to_string_lossy();
        let mut h = fnv1a_update(INIT, &[0x06]);
        h = fnv1a_update(h, &s.len().to_le_bytes());
        h = fnv1a_update(h, s.as_bytes());
        return Ok(Some(h));
    }
    Ok(None)
}

fn py_to_link_val(obj: &Bound<'_, PyAny>, depth: usize) -> PyResult<LinkVal> {
    if depth > LINK_MAX_DEPTH {
        return Err(PyValueError::new_err("value nested too deep"));
    }
    if obj.is_none() {
        return Ok(LinkVal::Null);
    }
    if obj.is_instance_of::<PyBool>() {
        return Ok(LinkVal::Bool(obj.extract::<bool>()?));
    }
    if obj.is_instance_of::<PyInt>() {
        let iv = obj
            .extract::<i64>()
            .map_err(|_| PyValueError::new_err("int out of 64-bit range"))?;
        return Ok(LinkVal::Int(iv));
    }
    if obj.is_instance_of::<PyFloat>() {
        return Ok(LinkVal::Float(obj.extract::<f64>()?));
    }
    if obj.is_instance_of::<PyString>() {
        let s = obj.downcast::<PyString>()?.to_str()?;
        return Ok(LinkVal::Str(s.to_owned()));
    }
    if obj.is_instance_of::<PyBytes>()
        || obj.is_instance_of::<PyByteArray>()
        || obj.is_instance_of::<PyMemoryView>()
    {
        let raw = obj.extract::<BytesLike>()?;
        let bytes = match raw {
            BytesLike::Bytes(_, _, _) => raw.as_slice().to_vec(),
            BytesLike::Owned(v) => v,
        };
        return Ok(LinkVal::Bytes(bytes));
    }
    if obj.is_instance_of::<PyList>() {
        let lst = obj.downcast::<PyList>()?;
        if lst.len() > LINK_MAX_ITEMS {
            return Err(PyValueError::new_err("list too long"));
        }
        let mut items = Vec::with_capacity(lst.len());
        for item in lst.iter() {
            items.push(py_to_link_val(&item, depth + 1)?);
        }
        return Ok(LinkVal::List(items));
    }
    if obj.is_instance_of::<PyTuple>() {
        let tup = obj.downcast::<PyTuple>()?;
        if tup.len() > LINK_MAX_ITEMS {
            return Err(PyValueError::new_err("list too long"));
        }
        let mut items = Vec::with_capacity(tup.len());
        for item in tup.iter() {
            items.push(py_to_link_val(&item, depth + 1)?);
        }
        return Ok(LinkVal::List(items));
    }
    if obj.is_instance_of::<PyDict>() {
        let dct = obj.downcast::<PyDict>()?;
        if dct.len() > LINK_MAX_ITEMS {
            return Err(PyValueError::new_err("map too long"));
        }
        let mut entries = Vec::with_capacity(dct.len());
        for (k, v) in dct.iter() {
            if !k.is_instance_of::<PyString>() {
                return Err(PyValueError::new_err("map keys must be str"));
            }
            let ks = k.downcast::<PyString>()?.to_str()?.to_owned();
            entries.push((ks, py_to_link_val(&v, depth + 1)?));
        }
        return Ok(LinkVal::Map(entries));
    }
    Err(PyValueError::new_err(format!(
        "cannot encode {}",
        obj.get_type().name()?
    )))
}

fn link_val_to_py(py: Python<'_>, val: &LinkVal) -> PyResult<PyObject> {
    Ok(match val {
        LinkVal::Null => py.None(),
        LinkVal::Bool(b) => b.into_py(py),
        LinkVal::Int(i) => i.into_py(py),
        LinkVal::Float(f) => f.into_py(py),
        LinkVal::Str(s) => s.into_py(py),
        LinkVal::Bytes(b) => PyBytes::new_bound(py, b).into_py(py),
        LinkVal::List(items) => {
            let out = PyList::empty_bound(py);
            for item in items {
                out.append(link_val_to_py(py, item)?)?;
            }
            out.into_py(py)
        }
        LinkVal::Map(entries) => {
            let d = PyDict::new_bound(py);
            for (k, v) in entries {
                d.set_item(k, link_val_to_py(py, v)?)?;
            }
            d.into_py(py)
        }
    })
}

fn link_val_exceeds_gil_threshold(val: &LinkVal, budget: &mut usize) -> bool {
    match val {
        LinkVal::Null | LinkVal::Bool(_) | LinkVal::Int(_) | LinkVal::Float(_) => {
            *budget = budget.saturating_sub(8);
        }
        LinkVal::Str(s) => {
            *budget = budget.saturating_sub(s.len().saturating_add(4));
        }
        LinkVal::Bytes(b) => {
            *budget = budget.saturating_sub(b.len().saturating_add(4));
        }
        LinkVal::List(items) => {
            *budget = budget.saturating_sub(4);
            for item in items {
                if link_val_exceeds_gil_threshold(item, budget) {
                    return true;
                }
            }
        }
        LinkVal::Map(entries) => {
            *budget = budget.saturating_sub(4);
            for (k, v) in entries {
                *budget = budget.saturating_sub(k.len().saturating_add(4));
                if *budget == 0 || link_val_exceeds_gil_threshold(v, budget) {
                    return true;
                }
            }
        }
    }
    *budget == 0
}

pub(super) fn link_val_est_len(val: Option<&LinkVal>) -> usize {
    match val {
        Some(v) => {
            let mut budget = GIL_RELEASE_MIN_BYTES;
            if link_val_exceeds_gil_threshold(v, &mut budget) {
                GIL_RELEASE_MIN_BYTES
            } else {
                GIL_RELEASE_MIN_BYTES - budget
            }
        }
        None => 0,
    }
}

#[pyfunction]
#[pyo3(signature = (ftype, seq = 0, body = None, has_body = false))]
pub fn link_encode_frame<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] ftype: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] seq: u64,
    body: Option<&Bound<'py, PyAny>>,
    has_body: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let val = if has_body {
        match body {
            Some(b) => Some(py_to_link_val(b, 0)?),
            None => Some(LinkVal::Null),
        }
    } else {
        body.map(|b| py_to_link_val(b, 0)).transpose()?
    };
    let est_len = link_val_est_len(val.as_ref());
    let wire = maybe_allow_threads!(py, est_len, rust_link_encode_frame(ftype, seq, val.as_ref()))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &wire))
}


#[pymethods]
impl PyLinkFrameDecoder {
    #[new]
    #[pyo3(signature = (max_frame = LINK_MAX_FRAME))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_frame: usize,
    ) -> Self {
        Self {
            state: Mutex::new(LinkDecoderState {
                buf: Vec::new(),
                pos: 0,
                max_frame,
            }),
        }
    }

    pub fn pending_bytes<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        let guard = self.state.lock().unwrap_or_else(|e| e.into_inner());
        PyBytes::new_bound(py, &guard.buf[guard.pos..])
    }

    pub fn feed<'py>(&self, py: Python<'py>, chunk: BytesLike) -> PyResult<Bound<'py, PyList>> {
        let decoded = py
            .allow_threads(|| -> Result<Vec<(u8, u64, Option<LinkVal>)>, String> {
                let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
                let max_buf = st.max_rx_cap();
                if !chunk.is_empty() {
                    let unread = st.buf.len().saturating_sub(st.pos);
                    if unread.checked_add(chunk.len()).is_none_or(|t| t > max_buf) {
                        st.reset();
                        return Err(format!("link RX buffer exceeds {max_buf} byte limit"));
                    }
                    if st.pos > 0 && st.buf.len().saturating_add(chunk.len()) > max_buf {
                        st.compact_force();
                    }
                    st.buf.extend_from_slice(&chunk);
                }
                let mut frames = Vec::new();
                while st.pos < st.buf.len() {
                    match rust_link_try_decode_frame(&st.buf[st.pos..], st.max_frame) {
                        Ok(Some((ftype, seq, body_opt, consumed))) => {
                            st.pos += consumed;
                            frames.push((ftype, seq, body_opt));
                        }
                        Ok(None) => break,
                        Err(e) => {
                            st.reset();
                            return Err(e.to_string());
                        }
                    }
                }
                st.compact();
                Ok(frames)
            })
            .map_err(PyValueError::new_err)?;
        let out = PyList::empty_bound(py);
        for (ftype, seq, body_opt) in decoded {
            let py_body = match body_opt {
                Some(ref v) => link_val_to_py(py, v)?,
                None => py.None(),
            };
            out.append((ftype, seq, py_body))?;
        }
        Ok(out)
    }
}

impl LinkDecoderState {
    #[inline]
    fn max_rx_cap(&self) -> usize {
        self.max_frame.saturating_mul(2).saturating_add(64).max(4096)
    }

    #[inline]
    fn reset(&mut self) {
        self.buf.clear();
        self.pos = 0;
        if self.buf.capacity() > 65_536 {
            self.buf.shrink_to(16_384);
        }
    }

    fn compact_force(&mut self) {
        if self.pos >= self.buf.len() {
            self.buf.clear();
            self.pos = 0;
        } else if self.pos > 0 {
            let rem = self.buf.len() - self.pos;
            self.buf.copy_within(self.pos.., 0);
            self.buf.truncate(rem);
            self.pos = 0;
        }
    }

    fn compact(&mut self) {
        if self.pos >= self.buf.len() {
            self.buf.clear();
            self.pos = 0;
            if self.buf.capacity() > 65_536 {
                self.buf.shrink_to(16_384);
            }
        } else if self.pos > GIL_RELEASE_MIN_BYTES || self.pos >= self.buf.len() / 2 {
            let rem = self.buf.len() - self.pos;
            self.buf.copy_within(self.pos.., 0);
            self.buf.truncate(rem);
            self.pos = 0;
        }
    }
}


#[pyfunction]
#[pyo3(signature = (key, cnonce, snonce, features = 0))]
pub fn link_server_proof_features<'py>(
    py: Python<'py>,
    key: BytesLike,
    cnonce: BytesLike,
    snonce: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] features: u64,
) -> Bound<'py, PyBytes> {
    let tag = protocols_core::unihome_link::link_server_proof_features(&key, &cnonce, &snonce, features);
    PyBytes::new_bound(py, &tag)
}

#[pyfunction]
#[pyo3(signature = (key, cnonce, snonce, features = 0))]
pub fn link_client_proof_features<'py>(
    py: Python<'py>,
    key: BytesLike,
    cnonce: BytesLike,
    snonce: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] features: u64,
) -> Bound<'py, PyBytes> {
    let tag = protocols_core::unihome_link::link_client_proof_features(&key, &cnonce, &snonce, features);
    PyBytes::new_bound(py, &tag)
}

#[pyfunction]
pub fn link_derive_session_mac_keys<'py>(
    py: Python<'py>,
    key: BytesLike,
    cnonce: BytesLike,
    snonce: BytesLike,
) -> (Bound<'py, PyBytes>, Bound<'py, PyBytes>) {
    let (c2s, s2c) = protocols_core::unihome_link::derive_session_mac_keys(&key, &cnonce, &snonce);
    (PyBytes::new_bound(py, &c2s), PyBytes::new_bound(py, &s2c))
}

#[pyfunction]
pub fn link_wrap_auth_frame<'py>(
    py: Python<'py>,
    key: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] direction: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] seq: u64,
    inner: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let k32: &[u8; 32] = key
        .as_slice()
        .try_into()
        .map_err(|_| PyValueError::new_err("MAC key must be 32 bytes"))?;
    let wrapped = maybe_allow_threads!(
        py,
        inner.len(),
        protocols_core::unihome_link::wrap_auth_frame(k32, direction, seq, &inner)
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &wrapped))
}

#[pyfunction]
#[pyo3(signature = (key, direction, mac_seq, ftype, seq = 0, body = None, has_body = false))]
#[allow(clippy::too_many_arguments)]
pub fn link_encode_auth_frame<'py>(
    py: Python<'py>,
    key: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] direction: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] mac_seq: u64,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] ftype: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] seq: u64,
    body: Option<&Bound<'py, PyAny>>,
    has_body: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let k32: &[u8; 32] = key
        .as_slice()
        .try_into()
        .map_err(|_| PyValueError::new_err("MAC key must be 32 bytes"))?;
    let val = if has_body {
        match body {
            Some(b) => Some(py_to_link_val(b, 0)?),
            None => Some(LinkVal::Null),
        }
    } else {
        body.map(|b| py_to_link_val(b, 0)).transpose()?
    };
    let est_len = link_val_est_len(val.as_ref());
    let wrapped = maybe_allow_threads!(
        py,
        est_len,
        (|| -> Result<Vec<u8>, String> {
            use protocols_core::unihome_link as ul;
            if direction != ul::MAC_DIR_C2S && direction != ul::MAC_DIR_S2C {
                return Err("bad auth direction".to_string());
            }
            if mac_seq == 0 {
                return Err("bad auth seq".to_string());
            }
            if ftype == 0 || ftype >= 0x80 {
                return Err("bad frame type".to_string());
            }
            let mut out = Vec::with_capacity(5 + ul::MAC_HDR_LEN + est_len + 16 + ul::MAC_TAG_LEN);
            out.resize(5 + ul::MAC_HDR_LEN, 0);
            out.push(ftype);
            ul::enc_uvarint_into(seq, &mut out);
            if let Some(v) = val.as_ref() {
                ul::encode_value_into(v, &mut out, 0).map_err(|e| e.to_string())?;
            }
            let inner_len = out.len() - (5 + ul::MAC_HDR_LEN);
            if inner_len > ul::MAX_FRAME {
                return Err("frame too large".to_string());
            }
            let payload_len = ul::MAC_HDR_LEN
                .checked_add(inner_len)
                .and_then(|v| v.checked_add(ul::MAC_TAG_LEN))
                .ok_or_else(|| "auth frame length overflow".to_string())?;
            if payload_len > ul::MAX_FRAME + ul::MAC_OVERHEAD {
                return Err("frame too large".to_string());
            }
            out[5] = direction;
            out[6..14].copy_from_slice(&mac_seq.to_be_bytes());
            let tag = mesh_core::crypto::hmac_sha256_parts(k32, &[&out[5..]]);
            out.extend_from_slice(&tag);
            let mut len_hdr = Vec::with_capacity(5);
            ul::enc_uvarint_into(payload_len as u64, &mut len_hdr);
            let hlen = len_hdr.len();
            let start = 5 - hlen;
            out[start..5].copy_from_slice(&len_hdr);
            if start > 0 {
                out.copy_within(start.., 0);
                out.truncate(out.len() - start);
            }
            Ok(out)
        })()
    )
    .map_err(PyValueError::new_err)?;
    Ok(PyBytes::new_bound(py, &wrapped))
}

#[pyfunction]
pub fn link_unwrap_auth_frame<'py>(
    py: Python<'py>,
    key: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] expected_direction: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] last_seq: u64,
    payload: BytesLike,
) -> PyResult<(u64, Bound<'py, PyBytes>)> {
    let k32: &[u8; 32] = key
        .as_slice()
        .try_into()
        .map_err(|_| PyValueError::new_err("MAC key must be 32 bytes"))?;
    let (seq, inner) = maybe_allow_threads!(
        py,
        payload.len(),
        protocols_core::unihome_link::unwrap_auth_frame(k32, expected_direction, last_seq, &payload)
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok((seq, PyBytes::new_bound(py, inner)))
}

#[pyfunction]
pub fn link_decode_frame_inner(
    py: Python<'_>,
    inner: BytesLike,
) -> PyResult<(u8, u64, PyObject)> {
    let (ftype, seq, body_opt) = maybe_allow_threads!(
        py,
        inner.len(),
        protocols_core::unihome_link::decode_frame_inner(&inner)
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    let py_body = match body_opt {
        Some(ref v) => link_val_to_py(py, v)?,
        None => py.None(),
    };
    Ok((ftype, seq, py_body))
}

#[pymethods]
impl PyLinkRawFrameDecoder {
    #[new]
    #[pyo3(signature = (max_frame = LINK_MAX_FRAME + protocols_core::unihome_link::MAC_OVERHEAD))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_frame: usize,
    ) -> Self {
        Self {
            state: Mutex::new(LinkDecoderState {
                buf: Vec::new(),
                pos: 0,
                max_frame,
            }),
        }
    }

    pub fn pending_bytes<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        let guard = self.state.lock().unwrap_or_else(|e| e.into_inner());
        PyBytes::new_bound(py, &guard.buf[guard.pos..])
    }

    pub fn feed<'py>(&self, py: Python<'py>, chunk: BytesLike) -> PyResult<Bound<'py, PyList>> {
        let raw_frames = py
            .allow_threads(|| -> Result<Vec<Vec<u8>>, String> {
                let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
                let max_buf = st.max_rx_cap();
                if !chunk.is_empty() {
                    let unread = st.buf.len().saturating_sub(st.pos);
                    if unread.checked_add(chunk.len()).is_none_or(|t| t > max_buf) {
                        st.reset();
                        return Err(format!("link RX buffer exceeds {max_buf} byte limit"));
                    }
                    if st.pos > 0 && st.buf.len().saturating_add(chunk.len()) > max_buf {
                        st.compact_force();
                    }
                    st.buf.extend_from_slice(&chunk);
                }
                let mut frames = Vec::new();
                while st.pos < st.buf.len() {
                    match protocols_core::unihome_link::try_decode_raw_frame(&st.buf[st.pos..], st.max_frame) {
                        Ok(Some((payload, consumed))) => {
                            let owned = payload.to_vec();
                            st.pos += consumed;
                            frames.push(owned);
                        }
                        Ok(None) => break,
                        Err(e) => {
                            st.reset();
                            return Err(e.to_string());
                        }
                    }
                }
                st.compact();
                Ok(frames)
            })
            .map_err(PyValueError::new_err)?;
        let out = PyList::empty_bound(py);
        for payload in raw_frames {
            out.append(PyBytes::new_bound(py, &payload))?;
        }
        Ok(out)
    }

    /// Zero-copy fused authenticated RX decode: slices varint length prefix, verifies
    /// directional HMAC-SHA256 + monotonic sequence, and decodes inner `LinkVal` frames
    /// entirely without holding the Python GIL.
    pub fn feed_auth<'py>(
        &self,
        py: Python<'py>,
        chunk: BytesLike,
        key: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] expected_direction: u8,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] last_seq: u64,
    ) -> PyResult<(u64, Bound<'py, PyList>)> {
        let k32: [u8; 32] = key
            .as_slice()
            .try_into()
            .map_err(|_| PyValueError::new_err("MAC key must be 32 bytes"))?;
        let (next_seq, decoded) = py
            .allow_threads(|| -> Result<(u64, Vec<(u8, u64, Option<LinkVal>)>), String> {
                let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
                let max_buf = st.max_rx_cap();
                if !chunk.is_empty() {
                    let unread = st.buf.len().saturating_sub(st.pos);
                    if unread.checked_add(chunk.len()).is_none_or(|t| t > max_buf) {
                        st.reset();
                        return Err(format!("link RX buffer exceeds {max_buf} byte limit"));
                    }
                    if st.pos > 0 && st.buf.len().saturating_add(chunk.len()) > max_buf {
                        st.compact_force();
                    }
                    st.buf.extend_from_slice(&chunk);
                }
                let mut cur_seq = last_seq;
                let mut frames = Vec::new();
                while st.pos < st.buf.len() {
                    match protocols_core::unihome_link::try_decode_raw_frame(&st.buf[st.pos..], st.max_frame) {
                        Ok(Some((payload, consumed))) => {
                            let res = protocols_core::unihome_link::unwrap_auth_frame(
                                &k32,
                                expected_direction,
                                cur_seq,
                                payload,
                            )
                            .and_then(|(nseq, inner)| {
                                let dec = protocols_core::unihome_link::decode_frame_inner(inner)?;
                                Ok((nseq, dec))
                            });
                            match res {
                                Ok((nseq, dec)) => {
                                    cur_seq = nseq;
                                    st.pos += consumed;
                                    frames.push(dec);
                                }
                                Err(e) => {
                                    st.reset();
                                    return Err(e.to_string());
                                }
                            }
                        }
                        Ok(None) => break,
                        Err(e) => {
                            st.reset();
                            return Err(e.to_string());
                        }
                    }
                }
                st.compact();
                Ok((cur_seq, frames))
            })
            .map_err(PyValueError::new_err)?;
        let out = PyList::empty_bound(py);
        for (ftype, seq, body_opt) in decoded {
            let py_body = match body_opt {
                Some(ref v) => link_val_to_py(py, v)?,
                None => py.None(),
            };
            out.append((ftype, seq, py_body))?;
        }
        Ok((next_seq, out))
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PyEsphomeStreamCodec>()?;
    m.add_class::<PyMqttStreamDecoder>()?;
    m.add_class::<PyLinkFrameDecoder>()?;
    m.add_class::<PyLinkRawFrameDecoder>()?;
    m.add_class::<PyPropDiffCache>()?;
    m.add_class::<PyRouteLatencyTable>()?;
    m.add_function(wrap_pyfunction!(mips_pack, m)?)?;
    m.add_function(wrap_pyfunction!(mips_unpack, m)?)?;
    m.add_function(wrap_pyfunction!(link_encode_frame, m)?)?;
    m.add_function(wrap_pyfunction!(link_server_proof_features, m)?)?;
    m.add_function(wrap_pyfunction!(link_client_proof_features, m)?)?;
    m.add_function(wrap_pyfunction!(link_derive_session_mac_keys, m)?)?;
    m.add_function(wrap_pyfunction!(link_wrap_auth_frame, m)?)?;
    m.add_function(wrap_pyfunction!(link_encode_auth_frame, m)?)?;
    m.add_function(wrap_pyfunction!(link_unwrap_auth_frame, m)?)?;
    m.add_function(wrap_pyfunction!(link_decode_frame_inner, m)?)?;
    Ok(())
}
