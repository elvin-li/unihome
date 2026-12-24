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
            let mut len_hdr = [0u8; 5];
            let mut v = payload_len as u64;
            let mut hlen = 0usize;
            while v >= 0x80 {
                len_hdr[hlen] = ((v & 0x7F) as u8) | 0x80;
                v >>= 7;
                hlen += 1;
            }
            len_hdr[hlen] = v as u8;
            hlen += 1;
            let start = 5 - hlen;
            out[start..5].copy_from_slice(&len_hdr[..hlen]);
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
