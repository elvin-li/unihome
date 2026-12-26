use crate::py_util::{dict_set, maybe_allow_threads, BytesLike};
use energy_core::{
    sm3_digest as rust_sm3_digest, sm3_hex as rust_sm3_hex, sm4_decrypt_b64 as rust_sm4_decrypt_b64,
    sm4_ecb_decrypt_b64 as rust_sm4_ecb_decrypt_b64,
    sm4_ecb_encrypt_b64 as rust_sm4_ecb_encrypt_b64, sm4_encrypt_b64 as rust_sm4_encrypt_b64,
};
use media_core::annexb::scan_annexb_ranges;
use media_core::{
    analyze_sdp_offer as rust_analyze_sdp, build_g2h_busybox_patch_cmd as rust_g2h_cmd,
    decrypt_smartcamera_image as rust_decrypt_img, ezviz_fallback_path as rust_ezviz_fallback,
    filter_and_sort_ice_candidates as rust_filter_sort_ice,
    find_g2h_patch_offsets as rust_find_g2h_offsets, generate_x25519_keypair as rust_x25519_kp,
    infer_rtsp_sub_path as rust_infer_rtsp_sub_path, is_blocked_webrtc_ip as rust_is_blocked_ip,
    packetize_h264_rtp as rust_packetize_rtp, patch_g2h_camera_binary as rust_patch_g2h_bin,
    patch_g2h_camera_gz as rust_patch_g2h_gz, rtsp_build_auth_header as rust_rtsp_auth,
    rtsp_build_request as rust_rtsp_req, rtsp_extract_sdp_codecs as rust_rtsp_codecs,
    rtsp_parse_response as rust_rtsp_parse, scrub_media_url as rust_scrub_media_url,
    x25519_public_from_private as rust_x25519_pub, x25519_shared_secret as rust_x25519_shared,
    AnnexBFramer as InnerAnnexBFramer,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use std::sync::Mutex;

#[pyclass]
pub struct AnnexBFramer {
    inner: Mutex<InnerAnnexBFramer>,
}

#[pymethods]
impl AnnexBFramer {
    #[new]
    #[pyo3(signature = (capacity = 65536))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] capacity: usize,
    ) -> Self {
        Self {
            inner: Mutex::new(InnerAnnexBFramer::new(capacity)),
        }
    }

    pub fn push<'py>(&self, py: Python<'py>, chunk: BytesLike) -> PyResult<Bound<'py, PyList>> {
        let items = maybe_allow_threads!(py, chunk.len(), self.inner.lock().unwrap_or_else(|e| e.into_inner()).push(&chunk));
        let out = PyList::empty_bound(py);
        for n in items {
            out.append(PyBytes::new_bound(py, &n))?;
        }
        Ok(out)
    }

    pub fn flush<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let items = self.inner.lock().unwrap_or_else(|e| e.into_inner()).flush();
        let out = PyList::empty_bound(py);
        for n in items {
            out.append(PyBytes::new_bound(py, &n))?;
        }
        Ok(out)
    }

    pub fn clear(&self) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).clear();
    }
}

#[pyfunction]
pub fn split_annexb_nalus<'py>(py: Python<'py>, stream: BytesLike) -> PyResult<Bound<'py, PyList>> {
    let ranges = maybe_allow_threads!(py, stream.len(), scan_annexb_ranges(&stream));
    let out = PyList::empty_bound(py);
    for (s, e) in ranges {
        out.append(PyBytes::new_bound(py, &stream[s..e]))?;
    }
    Ok(out)
}

#[pyfunction]
#[pyo3(signature = (nalu, mtu = 1200, payload_type = 96, seq_start = 1, timestamp = 0, ssrc = 1, marker_end = true))]
pub fn packetize_h264_rtp<'py>(
    py: Python<'py>,
    nalu: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] mtu: usize,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] payload_type: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] seq_start: u16,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] timestamp: u32,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] ssrc: u32,
    marker_end: bool,
) -> PyResult<(Bound<'py, PyList>, u16)> {
    let (pkts, next_seq) = maybe_allow_threads!(
        py,
        nalu.len(),
        rust_packetize_rtp(&nalu, mtu, payload_type, seq_start, timestamp, ssrc, marker_end)
    );
    let out = PyList::empty_bound(py);
    for p in pkts {
        out.append(PyBytes::new_bound(py, &p))?;
    }
    Ok((out, next_seq))
}

#[pyfunction]
pub fn decrypt_smartcamera_image<'py>(
    py: Python<'py>,
    enc_bytes: BytesLike,
    ssecurity_b64: &str,
    iv: BytesLike,
) -> Option<Bound<'py, PyBytes>> {
    let res = maybe_allow_threads!(
        py,
        enc_bytes.len(),
        rust_decrypt_img(&enc_bytes, ssecurity_b64, &iv)
    );
    res.map(|b| PyBytes::new_bound(py, &b))
}

#[pyfunction]
pub fn sm3_digest<'py>(py: Python<'py>, data: BytesLike) -> Bound<'py, PyBytes> {
    let out = maybe_allow_threads!(py, data.len(), rust_sm3_digest(&data));
    PyBytes::new_bound(py, &out)
}

#[pyfunction]
pub fn sm3_hex(py: Python<'_>, data: BytesLike) -> String {
    maybe_allow_threads!(py, data.len(), rust_sm3_hex(&data))
}

#[pyfunction]
pub fn sm4_encrypt_b64(py: Python<'_>, plain: &str, key: &str) -> PyResult<String> {
    maybe_allow_threads!(py, plain.len(), rust_sm4_encrypt_b64(plain, key))
        .map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
pub fn sm4_decrypt_b64(py: Python<'_>, blob: &str, key: &str) -> PyResult<String> {
    maybe_allow_threads!(py, blob.len(), rust_sm4_decrypt_b64(blob, key))
        .map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
pub fn sm4_ecb_encrypt_b64(py: Python<'_>, plain: &str, key: &str) -> PyResult<String> {
    maybe_allow_threads!(py, plain.len(), rust_sm4_ecb_encrypt_b64(plain, key))
        .map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
pub fn sm4_ecb_decrypt_b64(py: Python<'_>, blob: &str, key: &str) -> PyResult<String> {
    maybe_allow_threads!(py, blob.len(), rust_sm4_ecb_decrypt_b64(blob, key))
        .map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
#[pyo3(signature = (method, url, cseq = 1, extra_headers = vec![]))]
pub fn rtsp_build_request(
    method: &str,
    url: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] cseq: u32,
    extra_headers: Vec<(String, String)>,
) -> String {
    let refs: Vec<(&str, &str)> = extra_headers
        .iter()
        .map(|(k, v)| (k.as_str(), v.as_str()))
        .collect();
    rust_rtsp_req(method, url, cseq, &refs)
}

#[pyfunction]
pub fn rtsp_parse_response<'py>(
    py: Python<'py>,
    raw: BytesLike,
) -> PyResult<Bound<'py, PyDict>> {
    let resp = maybe_allow_threads!(py, raw.len(), rust_rtsp_parse(&raw));
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "status_code", resp.status_code);
    let hdrs = PyList::empty_bound(py);
    for (k, v) in resp.headers {
        hdrs.append((k, v))?;
    }
    dict_set!(py, d, "headers", hdrs);
    dict_set!(py, d, "body", resp.body);
    Ok(d)
}

#[pyfunction]
#[pyo3(signature = (method, uri, username, password, challenge, nc = None, cnonce = None))]
pub fn rtsp_build_auth_header(
    method: &str,
    uri: &str,
    username: &str,
    password: &str,
    challenge: &str,
    nc: Option<&str>,
    cnonce: Option<&str>,
) -> Option<String> {
    rust_rtsp_auth(method, uri, username, password, challenge, nc, cnonce)
}

#[pyfunction]
pub fn rtsp_extract_sdp_codecs(sdp: &str) -> Vec<String> {
    rust_rtsp_codecs(sdp)
}

#[pyfunction]
pub fn scrub_media_url(url: &str) -> String {
    rust_scrub_media_url(url)
}

#[pyfunction]
pub fn infer_rtsp_sub_path(url: &str) -> Option<String> {
    rust_infer_rtsp_sub_path(url)
}

#[pyfunction]
pub fn ezviz_fallback_path(url: &str) -> Option<String> {
    rust_ezviz_fallback(url)
}

#[pyfunction]
pub fn g2h_find_patch_offsets<'py>(
    py: Python<'py>,
    data: BytesLike,
) -> PyResult<Bound<'py, PyDict>> {
    let res = maybe_allow_threads!(py, data.len(), rust_find_g2h_offsets(&data))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "md5", res.md5);
    dict_set!(py, d, "task_offset", res.task_offset);
    dict_set!(py, d, "irled_offset", res.irled_offset);
    dict_set!(py, d, "task_patched", res.task_patched);
    dict_set!(py, d, "irled_patched", res.irled_patched);
    Ok(d)
}

fn patch_result_to_dict<'py>(
    py: Python<'py>,
    res: media_core::G2hPatchResult,
) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "original_md5", res.original_md5);
    dict_set!(py, d, "patched_md5", res.patched_md5);
    dict_set!(py, d, "task_offset", res.task_offset);
    dict_set!(py, d, "irled_offset", res.irled_offset);
    dict_set!(py, d, "task_already_patched", res.task_already_patched);
    dict_set!(py, d, "irled_already_patched", res.irled_already_patched);
    dict_set!(py, d, "patched_binary", PyBytes::new_bound(py, &res.patched_binary));
    Ok(d)
}

#[pyfunction]
pub fn g2h_patch_camera_binary<'py>(
    py: Python<'py>,
    data: BytesLike,
) -> PyResult<Bound<'py, PyDict>> {
    let res = maybe_allow_threads!(py, data.len(), rust_patch_g2h_bin(&data))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    patch_result_to_dict(py, res)
}

#[pyfunction]
pub fn g2h_patch_camera_gz<'py>(
    py: Python<'py>,
    gz_data: BytesLike,
) -> PyResult<Bound<'py, PyDict>> {
    let res = maybe_allow_threads!(py, gz_data.len(), rust_patch_g2h_gz(&gz_data))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    patch_result_to_dict(py, res)
}

#[pyfunction]
#[pyo3(signature = (task_offset, irled_offset, expected_md5 = None))]
pub fn g2h_build_busybox_patch_cmd(
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] task_offset: usize,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] irled_offset: usize,
    expected_md5: Option<&str>,
) -> PyResult<String> {
    rust_g2h_cmd(task_offset, irled_offset, expected_md5)
        .map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
#[pyo3(signature = (addr, extra_blocked_ips = vec![]))]
pub fn webrtc_is_blocked_ip(addr: &str, extra_blocked_ips: Vec<String>) -> bool {
    rust_is_blocked_ip(addr, &extra_blocked_ips)
}

#[pyfunction]
#[pyo3(signature = (candidates, preferred_lan_ip = None, extra_blocked_ips = vec![]))]
pub fn webrtc_filter_sort_candidates(
    candidates: Vec<String>,
    preferred_lan_ip: Option<&str>,
    extra_blocked_ips: Vec<String>,
) -> Vec<String> {
    rust_filter_sort_ice(&candidates, preferred_lan_ip, &extra_blocked_ips)
}

#[pyfunction]
#[pyo3(signature = (sdp, stream_codecs = None, source_count = 1))]
pub fn webrtc_analyze_sdp<'py>(
    py: Python<'py>,
    sdp: &str,
    stream_codecs: Option<Vec<String>>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] source_count: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let a = rust_analyze_sdp(sdp);
    let (need_h264, need_opus) = match stream_codecs {
        Some(ref cs) => {
            let refs: Vec<&str> = cs.iter().map(|s| s.as_str()).collect();
            a.needs_fallback_for_stream(&refs, source_count, sdp)
        }
        None => (a.need_h264_fallback, a.need_opus_fallback),
    };
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "wants_video", a.wants_video);
    dict_set!(py, d, "wants_audio", a.wants_audio);
    dict_set!(py, d, "codecs", a.codecs);
    dict_set!(py, d, "need_h264_fallback", need_h264);
    dict_set!(py, d, "need_opus_fallback", need_opus);
    Ok(d)
}

#[pyfunction]
pub fn xiaomi_x25519_keypair<'py>(
    py: Python<'py>,
) -> PyResult<(Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    let (pub_k, priv_k) = rust_x25519_kp().map_err(PyValueError::new_err)?;
    Ok((
        PyBytes::new_bound(py, &pub_k),
        PyBytes::new_bound(py, &priv_k),
    ))
}

#[pyfunction]
pub fn xiaomi_x25519_public_from_private<'py>(
    py: Python<'py>,
    private_key: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let pk: &[u8; 32] = private_key
        .as_slice()
        .try_into()
        .map_err(|_| PyValueError::new_err("private_key must be 32 bytes"))?;
    Ok(PyBytes::new_bound(py, &rust_x25519_pub(pk)))
}

#[pyfunction]
pub fn xiaomi_x25519_shared_secret<'py>(
    py: Python<'py>,
    private_key: BytesLike,
    peer_public: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let sk: &[u8; 32] = private_key
        .as_slice()
        .try_into()
        .map_err(|_| PyValueError::new_err("private_key must be 32 bytes"))?;
    let pk: &[u8; 32] = peer_public
        .as_slice()
        .try_into()
        .map_err(|_| PyValueError::new_err("peer_public must be 32 bytes"))?;
    let shared = rust_x25519_shared(sk, pk).map_err(PyValueError::new_err)?;
    Ok(PyBytes::new_bound(py, &shared))
}


#[pyfunction]
pub fn sm4_ecb_encrypt_bytes<'py>(
    py: Python<'py>,
    plain: BytesLike,
    key: &str,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, plain.len(), energy_core::sm4_ecb_encrypt_bytes(&plain, key))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn sm4_ecb_decrypt_bytes<'py>(
    py: Python<'py>,
    ciphertext: BytesLike,
    key: &str,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(
        py,
        ciphertext.len(),
        energy_core::sm4_ecb_decrypt_bytes(&ciphertext, key)
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn compute_month_bill_py(
    py: Python<'_>,
    config_json: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] prev_kwh: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] valley_kwh: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] flat_kwh: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] peak_kwh: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] tip_kwh: f64,
) -> PyResult<String> {
    maybe_allow_threads!(
        py,
        config_json.len(),
        (|| -> Result<String, String> {
            let cfg: energy_core::TariffConfig = serde_json::from_str(config_json)
                .map_err(|e| format!("invalid tariff config: {e}"))?;
            let raw = energy_core::compute_month_bill_json(
                &cfg, prev_kwh, valley_kwh, flat_kwh, peak_kwh, tip_kwh,
            );
            String::from_utf8(raw).map_err(|e| e.to_string())
        })()
    )
    .map_err(PyValueError::new_err)
}


#[pyfunction]
#[pyo3(signature = (config_json, current_tier = 0, current_hour = 0, duration_hours = 2, schedule_json = None))]
pub fn recommend_valley_window_py<'py>(
    py: Python<'py>,
    config_json: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] current_tier: usize,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] current_hour: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] duration_hours: u8,
    schedule_json: Option<&str>,
) -> PyResult<Bound<'py, PyDict>> {
    let total_len = config_json.len() + schedule_json.map_or(0, str::len);
    let adv = maybe_allow_threads!(
        py,
        total_len,
        (|| -> Result<_, String> {
            let cfg: energy_core::TariffConfig = serde_json::from_str(config_json)
                .map_err(|e| format!("invalid tariff config: {e}"))?;
            let sched: energy_core::TouHourSchedule = match schedule_json {
                Some(s) if !s.trim().is_empty() => serde_json::from_str(s)
                    .map_err(|e| format!("invalid TOU schedule: {e}"))?,
                _ => energy_core::TouHourSchedule::default(),
            };
            Ok(energy_core::recommend_valley_window(
                &cfg,
                &sched,
                current_tier,
                current_hour,
                duration_hours,
            ))
        })()
    )
    .map_err(PyValueError::new_err)?;
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "recommended_start_hour", adv.recommended_start_hour);
    dict_set!(py, d, "delay_hours", adv.delay_hours);
    dict_set!(py, d, "avg_unit_price", adv.avg_unit_price);
    dict_set!(py, d, "immediate_avg_price", adv.immediate_avg_price);
    dict_set!(py, d, "estimated_saving_ratio", adv.estimated_saving_ratio);
    Ok(d)
}

#[pyfunction]
#[pyo3(signature = (used_hours, max_hours, remaining_pct_override = None))]
pub fn evaluate_consumable_life_py<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] used_hours: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] max_hours: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_finite_f64_strict")] remaining_pct_override: Option<f64>,
) -> PyResult<Bound<'py, PyDict>> {
    let rep = energy_core::evaluate_consumable_life(used_hours, max_hours, remaining_pct_override);
    let lvl = match rep.level {
        energy_core::ConsumableAlertLevel::Normal => "normal",
        energy_core::ConsumableAlertLevel::ReplaceSoon => "replace_soon",
        energy_core::ConsumableAlertLevel::Expired => "expired",
    };
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "remaining_pct", rep.remaining_pct);
    dict_set!(py, d, "remaining_hours", rep.remaining_hours);
    dict_set!(py, d, "level", lvl);
    Ok(d)
}


#[pyfunction]
pub fn remux_ts_segments_to_mp4_py<'py>(
    py: Python<'py>,
    segments: Vec<BytesLike>,
) -> PyResult<Bound<'py, PyBytes>> {
    let mp4_bytes = py
        .allow_threads(|| {
            let slices: Vec<&[u8]> = segments.iter().map(|b| b.as_slice()).collect();
            media_core::ts_remux::remux_ts_segments_to_mp4(&slices)
        })
        .map_err(PyValueError::new_err)?;
    Ok(PyBytes::new_bound(py, &mp4_bytes))
}

#[pyfunction]
pub fn parse_h265_sps_dims_py(sps: BytesLike) -> (u16, u16) {
    media_core::parse_h265_sps_dims(&sps)
}

#[pyfunction]
pub fn decrypt_aes128_cbc_lenient_py<'py>(
    py: Python<'py>,
    enc: BytesLike,
    key: BytesLike,
    iv: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let k = crate::py_util::expect_16_bytes(&key, "AES-128 key")?;
    let v = crate::py_util::expect_16_bytes(&iv, "AES-128 IV")?;
    let plain = maybe_allow_threads!(
        py,
        enc.len(),
        media_core::decrypt_aes128_cbc_lenient(&enc, k, v)
    )
    .map_err(PyValueError::new_err)?;
    Ok(PyBytes::new_bound(py, &plain))
}

#[pyclass(name = "HlsArchiveRemuxer")]
pub struct PyHlsArchiveRemuxer {
    inner: Mutex<media_core::HlsArchiveRemuxer>,
}

#[pymethods]
impl PyHlsArchiveRemuxer {
    #[new]
    #[pyo3(signature = (work_dir, allow_disk_fallback = true))]
    pub fn new(work_dir: &str, allow_disk_fallback: bool) -> Self {
        Self {
            inner: Mutex::new(media_core::HlsArchiveRemuxer::new(
                std::path::PathBuf::from(work_dir),
                allow_disk_fallback,
            )),
        }
    }

    pub fn segments_ingested(&self) -> usize {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .segments_ingested()
    }

    #[pyo3(signature = (raw_seg, key = None, iv = None))]
    pub fn push_segment(
        &self,
        py: Python<'_>,
        raw_seg: BytesLike,
        key: Option<BytesLike>,
        iv: Option<BytesLike>,
    ) -> PyResult<()> {
        let key_iv_owned: Option<([u8; 16], [u8; 16])> = match (key, iv) {
            (Some(kb), Some(ib)) => {
                let k = *crate::py_util::expect_16_bytes(&kb, "AES-128 key")?;
                let v = *crate::py_util::expect_16_bytes(&ib, "AES-128 IV")?;
                Some((k, v))
            }
            (None, None) => None,
            _ => {
                return Err(PyValueError::new_err(
                    "key and iv must both be provided or both be None",
                ))
            }
        };
        py.allow_threads(|| {
            let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            let pair_ref = key_iv_owned.as_ref().map(|(k, v)| (k, v));
            guard.push_segment(&raw_seg, pair_ref)
        })
        .map_err(PyValueError::new_err)
    }

    pub fn finish_to_path<'py>(
        &self,
        py: Python<'py>,
        out_mp4_path: &str,
    ) -> PyResult<PyObject> {
        let out_path = std::path::PathBuf::from(out_mp4_path);
        let outcome = py
            .allow_threads(|| {
                let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
                guard.finish_to_path(&out_path)
            })
            .map_err(PyValueError::new_err)?;
        match outcome {
            media_core::HlsArchiveFinishOutcome::NativeMp4 {
                bytes_written,
                width,
                height,
            } => Ok(("native_mp4", bytes_written, width, height).into_py(py)),
            media_core::HlsArchiveFinishOutcome::FallbackSegments {
                is_ts,
                part_paths,
                reason,
            } => {
                let path_strs: Vec<String> = part_paths
                    .into_iter()
                    .map(|p| p.to_string_lossy().into_owned())
                    .collect();
                Ok(("fallback", is_ts, path_strs, reason).into_py(py))
            }
        }
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<AnnexBFramer>()?;
    m.add_class::<PyHlsArchiveRemuxer>()?;
    m.add_function(wrap_pyfunction!(split_annexb_nalus, m)?)?;
    m.add_function(wrap_pyfunction!(packetize_h264_rtp, m)?)?;
    m.add_function(wrap_pyfunction!(decrypt_smartcamera_image, m)?)?;
    m.add_function(wrap_pyfunction!(sm3_digest, m)?)?;
    m.add_function(wrap_pyfunction!(sm3_hex, m)?)?;
    m.add_function(wrap_pyfunction!(sm4_encrypt_b64, m)?)?;
    m.add_function(wrap_pyfunction!(sm4_decrypt_b64, m)?)?;
    m.add_function(wrap_pyfunction!(sm4_ecb_encrypt_b64, m)?)?;
    m.add_function(wrap_pyfunction!(sm4_ecb_decrypt_b64, m)?)?;
    m.add_function(wrap_pyfunction!(rtsp_build_request, m)?)?;
    m.add_function(wrap_pyfunction!(rtsp_parse_response, m)?)?;
    m.add_function(wrap_pyfunction!(rtsp_build_auth_header, m)?)?;
    m.add_function(wrap_pyfunction!(rtsp_extract_sdp_codecs, m)?)?;
    m.add_function(wrap_pyfunction!(scrub_media_url, m)?)?;
    m.add_function(wrap_pyfunction!(infer_rtsp_sub_path, m)?)?;
    m.add_function(wrap_pyfunction!(ezviz_fallback_path, m)?)?;
    m.add_function(wrap_pyfunction!(g2h_find_patch_offsets, m)?)?;
    m.add_function(wrap_pyfunction!(g2h_patch_camera_binary, m)?)?;
    m.add_function(wrap_pyfunction!(g2h_patch_camera_gz, m)?)?;
    m.add_function(wrap_pyfunction!(g2h_build_busybox_patch_cmd, m)?)?;
    m.add_function(wrap_pyfunction!(webrtc_is_blocked_ip, m)?)?;
    m.add_function(wrap_pyfunction!(webrtc_filter_sort_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(webrtc_analyze_sdp, m)?)?;
    m.add_function(wrap_pyfunction!(xiaomi_x25519_keypair, m)?)?;
    m.add_function(wrap_pyfunction!(xiaomi_x25519_public_from_private, m)?)?;
    m.add_function(wrap_pyfunction!(xiaomi_x25519_shared_secret, m)?)?;
    m.add_function(wrap_pyfunction!(sm4_ecb_encrypt_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(sm4_ecb_decrypt_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(compute_month_bill_py, m)?)?;
    m.add_function(wrap_pyfunction!(recommend_valley_window_py, m)?)?;
    m.add_function(wrap_pyfunction!(evaluate_consumable_life_py, m)?)?;
    m.add_function(wrap_pyfunction!(remux_ts_segments_to_mp4_py, m)?)?;
    m.add_function(wrap_pyfunction!(parse_h265_sps_dims_py, m)?)?;
    m.add_function(wrap_pyfunction!(decrypt_aes128_cbc_lenient_py, m)?)?;
    Ok(())
}
