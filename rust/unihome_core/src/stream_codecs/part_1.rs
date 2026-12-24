#![allow(unused_imports)]
use super::*;


#[pymethods]
impl PyLinkFrameDecoder {
    #[new]
    #[pyo3(signature = (max_frame = LINK_MAX_FRAME))]
    pub fn new(max_frame: usize) -> Self {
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
    pub(super) fn max_rx_cap(&self) -> usize {
        self.max_frame.saturating_mul(2).saturating_add(64).max(4096)
    }

    #[inline]
    pub(super) fn reset(&mut self) {
        self.buf.clear();
        self.pos = 0;
        if self.buf.capacity() > 65_536 {
            self.buf.shrink_to(16_384);
        }
    }

    pub(super) fn compact_force(&mut self) {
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

    pub(super) fn compact(&mut self) {
        if self.pos >= self.buf.len() {
            self.buf.clear();
            self.pos = 0;
            if self.buf.capacity() > 65_536 {
                self.buf.shrink_to(16_384);
            }
        } else if self.pos > GIL_RELEASE_MIN_BYTES || self.pos * 2 >= self.buf.len() {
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
    features: u64,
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
    features: u64,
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
    direction: u8,
    seq: u64,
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
    direction: u8,
    mac_seq: u64,
    ftype: u8,
    seq: u64,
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
        rust_link_encode_frame(ftype, seq, val.as_ref()).and_then(|wire| {
            let inner = protocols_core::unihome_link::strip_frame_length(&wire)?;
            protocols_core::unihome_link::wrap_auth_frame(k32, direction, mac_seq, inner)
        })
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &wrapped))
}

#[pyfunction]
pub fn link_unwrap_auth_frame<'py>(
    py: Python<'py>,
    key: BytesLike,
    expected_direction: u8,
    last_seq: u64,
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
    pub fn new(max_frame: usize) -> Self {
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
        expected_direction: u8,
        last_seq: u64,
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
