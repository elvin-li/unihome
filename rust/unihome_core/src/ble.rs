#![allow(unused_imports)]
use crate::py_util::{dict_set, extract_mac_u64, maybe_allow_threads, BytesLike, MAX_TRACKED_MACS};
use mesh_core::crypto::{
    aes128_ccm_decrypt, aes128_ccm_encrypt, aes128_cmac, aes128_ecb_encrypt,
    aes128_ecb_encrypt_raw, ccm_keystream_xor, derive_beacon_key, derive_identity_key, mesh_k1,
    mesh_k2, mesh_k3, mesh_k4, mesh_s1, rgb_to_hsl16 as rust_rgb_to_hsl16, sar_encode as rust_sar_encode,
    verify_secure_network_beacon as rust_verify_beacon, Aes128Enc, AesKeyInit,
};
use mesh_core::esphome::{
    decode_esphome_raw_advs_ref, for_each_esphome_raw_adv, has_relevant_ble_ad as rust_has_rel,
};
use mesh_core::hci_tap::{
    parse_ble_ad_ltv as rust_parse_ble_ad_ltv,
    parse_hci_le_adv_reports as rust_parse_hci_le_adv_reports,
    HciTapDecoder as InnerHciTapDecoder, ParsedHciAdv,
};
use mesh_core::macos_ble::MacosBleScanner as InnerMacosBleScanner;
use mesh_core::mesh_pdu::{
    build_device_nonce, decrypt_access_payload_with_cipher as rust_decrypt_access_with_cipher,
    decrypt_network_pdu as rust_decrypt_network_pdu,
    encrypt_access_payload_with_cipher as rust_encrypt_access_with_cipher,
    encrypt_network_pdu as rust_encrypt_network_pdu, MeshKeySet,
};
use mesh_core::mibeacon::{
    decrypt_mibeacon_frame, decrypt_mibeacon_ref_with_cipher,
    expand_legacy_beaconkey as rust_expand_bkey, extract_fe95_dedup_fields as rust_extract_fe95,
    extract_mibeacon_full_counter_ref, is_placeholder_beaconkey as rust_is_ph_bkey, parse_mibeacon,
    parse_mibeacon_objects as rust_parse_objs, parse_mibeacon_objects_ref, parse_mibeacon_ref,
    u64_to_mac_le,
};
use mesh_core::BleMeshEngine as InnerBleEngine;
#[cfg(feature = "mesh-runtime")]
use mesh_proto::runtime_core::{
    MeshRuntimeCore as InnerMeshRuntimeCore, MutationValue, NativeMutation,
};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyTuple};
use rustc_hash::{FxHashMap, FxHashSet};
use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex};

const MAX_DEDUP_WINDOW: usize = 1024;
const REBOOT_SILENCE_MS: u64 = 600_000;
const U32_HALF: u32 = 0x7FFF_FFFF;

struct CachedBleKey {
    cipher: Aes128Enc,
    raw_key: [u8; 16],
    is_legacy_12: bool,
    max_cnt: Option<u32>,
    cnt_mask: u64,
    last_seen_ms: u64,
    reboot_cnt: Option<u32>,
    reboot_hits: u8,
    auth_payloads: VecDeque<Vec<u8>>,
    dedup_window: usize,
}

struct BleEngineState {
    inner: InnerBleEngine,
    mibeacon_keys: FxHashMap<u64, CachedBleKey>,
    tracked_set: Arc<FxHashSet<u64>>,
    tracked_enabled: bool,
}

#[pyclass]
pub struct BleMeshEngine {
    state: Mutex<BleEngineState>,
}

enum TrackedFilter {
    Small(Vec<u64>),
    Set(FxHashSet<u64>),
    SharedSet(Arc<FxHashSet<u64>>),
}

#[pyclass(name = "HciTapDecoder")]
pub struct PyHciTapDecoder {
    inner: Mutex<InnerHciTapDecoder>,
}

#[pyclass(name = "MeshPduCodec")]
pub struct PyMeshPduCodec {
    keys: MeshKeySet,
    app_cipher: Aes128Enc,
}

#[pyclass]
pub struct MacosBleScanner {
    inner: InnerMacosBleScanner,
}

#[cfg(feature = "mesh-runtime")]
#[pyclass(name = "MeshRuntimeCore")]
pub struct PyMeshRuntimeCore {
    inner: InnerMeshRuntimeCore,
}

#[pyclass(name = "MeshHealthEngine")]
pub struct PyMeshHealthEngine {
    inner: Mutex<mesh_core::health::MeshHealthEngine>,
}

#[pyclass(name = "RdtReassembler")]
pub struct PyRdtReassembler {
    inner: Mutex<mesh_core::mesh_provision::RdtReassembler>,
}


#[pyclass(name = "ProxyLinkScorer")]
pub struct PyProxyLinkScorer {
    inner: Mutex<mesh_core::health::ProxyLinkScorer>,
}

impl CachedBleKey {
    fn new(cipher: Aes128Enc, raw_key: [u8; 16], dedup_window: usize, is_legacy_12: bool) -> Self {
        let cap = dedup_window.clamp(2, MAX_DEDUP_WINDOW);
        Self {
            cipher,
            raw_key,
            is_legacy_12,
            max_cnt: None,
            cnt_mask: 0,
            last_seen_ms: 0,
            reboot_cnt: None,
            reboot_hits: 0,
            auth_payloads: VecDeque::with_capacity(cap),
            dedup_window: cap,
        }
    }

    fn seed(&mut self, cnt: u32, now_ms: u64, payload: &[u8]) {
        self.max_cnt = Some(cnt);
        self.cnt_mask = 1;
        self.last_seen_ms = now_ms;
        self.reboot_cnt = None;
        self.reboot_hits = 0;
        self.auth_payloads.clear();
        if !payload.is_empty() {
            self.auth_payloads.push_back(payload.to_vec());
        }
    }

    fn record_payload(&mut self, payload: &[u8]) {
        if payload.is_empty() {
            return;
        }
        let cap = self.dedup_window.clamp(2, MAX_DEDUP_WINDOW);
        while self.auth_payloads.len() >= cap {
            self.auth_payloads.pop_front();
        }
        self.auth_payloads.push_back(payload.to_vec());
    }

    /// Exact mirror of UniHome `BleAdapter._accept_v4_counter`.
    /// Returns `(accepted, reset_triggered)`.
    fn accept_v4_counter(&mut self, cnt: u32, now_ms: u64) -> (bool, bool) {
        let Some(max_cnt) = self.max_cnt else {
            self.max_cnt = Some(cnt);
            self.cnt_mask = 1;
            self.last_seen_ms = now_ms;
            self.reboot_cnt = None;
            self.reboot_hits = 0;
            return (true, false);
        };
        let fwd = cnt.wrapping_sub(max_cnt);
        if (1..=U32_HALF).contains(&fwd) {
            self.cnt_mask = if fwd < 64 {
                (self.cnt_mask << fwd) | 1
            } else {
                1
            };
            self.max_cnt = Some(cnt);
            self.last_seen_ms = now_ms;
            self.reboot_cnt = None;
            self.reboot_hits = 0;
            return (true, false);
        }
        let bwd = max_cnt.wrapping_sub(cnt);
        let in_window = bwd < 64 && cnt != 0;
        let next_after_reboot = self.reboot_cnt.is_some_and(|rc| cnt == rc.wrapping_add(1));
        let seen_in_window = in_window && (self.cnt_mask & (1u64 << bwd)) != 0;
        if (fwd == 0 || seen_in_window) && !next_after_reboot {
            return (false, false);
        }
        if in_window && self.reboot_cnt.is_none() {
            self.cnt_mask |= 1u64 << bwd;
            self.last_seen_ms = now_ms;
            return (true, false);
        }
        let mut reset_ok = false;
        if self.last_seen_ms > 0
            && now_ms.saturating_sub(self.last_seen_ms) >= REBOOT_SILENCE_MS
            && (cnt < max_cnt || cnt <= 1)
        {
            reset_ok = true;
        } else if self.reboot_cnt.is_some_and(|rc| cnt > rc) && (!in_window || next_after_reboot) {
            self.reboot_hits = self.reboot_hits.saturating_add(1);
            self.reboot_cnt = Some(cnt);
            if self.reboot_hits >= 2 {
                reset_ok = true;
            }
        } else if !in_window && cnt < max_cnt {
            self.reboot_cnt = Some(cnt);
            self.reboot_hits = 1;
        }
        if !reset_ok {
            return (false, false);
        }
        self.auth_payloads.clear();
        self.reboot_cnt = None;
        self.reboot_hits = 0;
        self.max_cnt = Some(cnt);
        self.cnt_mask = 1;
        self.last_seen_ms = now_ms;
        (true, true)
    }
}


#[pymethods]
impl BleMeshEngine {
    #[new]
    #[pyo3(signature = (capacity = 2048))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] capacity: usize,
    ) -> Self {
        Self {
            state: Mutex::new(BleEngineState {
                inner: InnerBleEngine::new(capacity),
                mibeacon_keys: FxHashMap::default(),
                tracked_set: Arc::new(FxHashSet::default()),
                tracked_enabled: false,
            }),
        }
    }

    pub fn set_tracked_macs(&self, macs: &Bound<'_, PyAny>) -> PyResult<()> {
        let cap = macs.len().unwrap_or(0).min(MAX_TRACKED_MACS);
        let mut new_set = FxHashSet::with_capacity_and_hasher(cap, Default::default());
        for item in macs.iter()? {
            let m = extract_mac_u64(&item?)?;
            if m != 0 {
                new_set.insert(m);
            }
        }
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        st.tracked_set = Arc::new(new_set);
        st.tracked_enabled = true;
        Ok(())
    }

    pub fn add_tracked_mac(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        st.tracked_enabled = true;
        if mac != 0 {
            Arc::make_mut(&mut st.tracked_set).insert(mac);
        }
    }

    pub fn remove_tracked_mac(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) -> bool {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if !st.tracked_set.contains(&mac) {
            return false;
        }
        Arc::make_mut(&mut st.tracked_set).remove(&mac)
    }

    pub fn clear_tracked_macs(&self) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if !st.tracked_set.is_empty() {
            st.tracked_set = Arc::new(FxHashSet::default());
        }
        st.tracked_enabled = false;
    }

    pub fn tracked_macs_len(&self) -> usize {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .tracked_set
            .len()
    }

    #[pyo3(signature = (payload, relevant_only = false))]
    pub fn decode_esphome_raw_advs<'py>(
        &self,
        py: Python<'py>,
        payload: BytesLike,
        relevant_only: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        let out = PyList::empty_bound(py);
        let tracked = {
            let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            if !st.tracked_enabled || st.tracked_set.is_empty() {
                None
            } else {
                Some(TrackedFilter::SharedSet(Arc::clone(&st.tracked_set)))
            }
        };
        decode_esphome_advs_into_list(py, &payload, relevant_only, tracked.as_ref(), &out)?;
        Ok(out)
    }

    pub fn pin_device(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .pin_device(mac);
    }

    pub fn unpin_device(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .unpin_device(mac);
    }

    pub fn invalidate_device(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        st.inner.invalidate_device(mac);
        if let Some(kentry) = st.mibeacon_keys.get_mut(&mac) {
            kentry.max_cnt = None;
            kentry.cnt_mask = 0;
            kentry.last_seen_ms = 0;
            kentry.reboot_cnt = None;
            kentry.reboot_hits = 0;
            kentry.auth_payloads.clear();
        }
    }

    #[pyo3(signature = (mac, key, dedup_window = 8))]
    pub fn register_mibeacon_key(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
        key: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] dedup_window: usize,
    ) -> bool {
        if mac == 0 || rust_is_ph_bkey(&key) {
            return false;
        }
        let is_legacy_12 = key.len() == 12;
        let key16: [u8; 16] = if key.len() == 16 {
            key.as_slice().try_into().unwrap()
        } else if is_legacy_12 {
            let Ok(exp) = rust_expand_bkey(&key, true) else {
                return false;
            };
            let Ok(k16) = exp.as_slice().try_into() else {
                return false;
            };
            k16
        } else {
            return false;
        };
        let dedup_cap = dedup_window.clamp(2, MAX_DEDUP_WINDOW);
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(existing) = st.mibeacon_keys.get(&mac) {
            if existing.raw_key == key16
                && existing.dedup_window == dedup_cap
                && existing.is_legacy_12 == is_legacy_12
            {
                return true;
            }
        }
        let cipher = Aes128Enc::new((&key16).into());
        st.mibeacon_keys
            .insert(mac, CachedBleKey::new(cipher, key16, dedup_cap, is_legacy_12));
        st.inner.pin_device(mac);
        st.inner.invalidate_device(mac);
        true
    }

    pub fn seed_mibeacon_v4_state(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] cnt: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_ms: u64,
        payload: BytesLike,
    ) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(kentry) = st.mibeacon_keys.get_mut(&mac) {
            if kentry.is_legacy_12 {
                return;
            }
            if kentry.max_cnt.is_none() {
                kentry.seed(cnt, now_ms, &payload);
            } else {
                let (accepted, _) = kentry.accept_v4_counter(cnt, now_ms);
                if accepted && !kentry.auth_payloads.iter().any(|p| p.as_slice() == &*payload) {
                    kentry.record_payload(&payload);
                }
            }
        }
    }

    pub fn unregister_mibeacon_key(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if st.mibeacon_keys.remove(&mac).is_some() {
            st.inner.unpin_device(mac);
            st.inner.invalidate_device(mac);
        }
    }

    pub fn clear_mibeacon_keys(&self) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let macs: Vec<u64> = st.mibeacon_keys.keys().copied().collect();
        st.mibeacon_keys.clear();
        for mac in macs {
            st.inner.unpin_device(mac);
            st.inner.invalidate_device(mac);
        }
    }

    /// Single-FFI fused MiBeacon v4/v5 ingest (pre-decrypt payload check + ARMv8 AES-CCM + exact UniHome replay + TLV split).
    /// Returns `Some((status, mac_u64, pdid, cnt, objs_opt, registered))`:
    /// - `status == 0`: duplicate/replay (RSSI observed)
    /// - `status == 1`: authenticated & decrypted (`objs` is list of `(eid, bytes)`)
    /// - `status == 2`: bad/malformed frame
    /// - `None`: fallback to Python path (unknown/unregistered/plain/v2/mesh/auth-error).
    #[allow(clippy::type_complexity)]
    #[pyo3(signature = (proxy_id, raw, fallback_mac_u64 = 0, rssi = -75, now_ms = 0))]
    pub fn ingest_mibeacon_fast<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] proxy_id: u16,
        raw: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] fallback_mac_u64: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] rssi: i16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_ms: u64,
    ) -> PyResult<Option<(u8, u64, u16, u32, Option<Bound<'py, PyList>>, bool)>> {
        let fb_ml = (fallback_mac_u64 != 0).then(|| u64_to_mac_le(fallback_mac_u64));
        let Ok(fr) = parse_mibeacon_ref(&raw, fb_ml) else {
            return Ok(Some((2, 0, 0, 0, None, false)));
        };
        if !fr.has_object || !fr.encrypted || fr.version < 4 || fr.is_mesh {
            return Ok(None);
        }
        enum PlainBuf {
            Inline([u8; 32], u8),
            Heap(Vec<u8>),
        }
        enum FastOut {
            Fallback,
            Dup(u8, u64, u16, u32, bool),
            Decrypted(u64, u16, u32, PlainBuf, bool),
        }
        let res = {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            let BleEngineState {
                ref mut inner,
                ref mut mibeacon_keys,
                ..
            } = *st;
            let Some(kentry) = mibeacon_keys.get_mut(&fr.mac_u64) else {
                if fr.mac_u64 != 0 && proxy_id != 0 {
                    inner.observe_rssi(proxy_id, fr.mac_u64, rssi);
                }
                return Ok(None);
            };
            if kentry.is_legacy_12 {
                if fr.mac_u64 != 0 && proxy_id != 0 {
                    inner.observe_rssi(proxy_id, fr.mac_u64, rssi);
                }
                return Ok(None);
            }
            let full_cnt = extract_mibeacon_full_counter_ref(&fr);
            if kentry.reboot_cnt.is_none()
                && kentry
                    .auth_payloads
                    .iter()
                    .any(|p| p.as_slice() == fr.payload)
            {
                if proxy_id != 0 {
                    inner.ingest_frame_and_check_new(proxy_id, fr.mac_u64, &raw, rssi, now_ms);
                }
                FastOut::Dup(0, fr.mac_u64, fr.product_id, full_cnt, fr.registered)
            } else if let Ok((plain, cnt)) =
                decrypt_mibeacon_ref_with_cipher(&fr, Some(&kentry.cipher), &kentry.raw_key)
            {
                let (accepted, reset_ok) = kentry.accept_v4_counter(cnt, now_ms);
                if !accepted {
                    if proxy_id != 0 {
                        inner.observe_rssi(proxy_id, fr.mac_u64, rssi);
                    }
                    FastOut::Dup(0, fr.mac_u64, fr.product_id, cnt, fr.registered)
                } else {
                    if reset_ok {
                        inner.invalidate_device(fr.mac_u64);
                    }
                    kentry.record_payload(fr.payload);
                    if proxy_id != 0 {
                        inner.ingest_frame_and_check_new(proxy_id, fr.mac_u64, &raw, rssi, now_ms);
                    }
                    let pbuf = if plain.len() <= 32 {
                        let mut arr = [0u8; 32];
                        arr[..plain.len()].copy_from_slice(&plain);
                        PlainBuf::Inline(arr, plain.len() as u8)
                    } else {
                        PlainBuf::Heap(plain.into_vec())
                    };
                    FastOut::Decrypted(fr.mac_u64, fr.product_id, cnt, pbuf, fr.registered)
                }
            } else {
                FastOut::Fallback
            }
        };
        match res {
            FastOut::Fallback => Ok(None),
            FastOut::Dup(s, mac_u64, pdid, cnt, reg) => Ok(Some((s, mac_u64, pdid, cnt, None, reg))),
            FastOut::Decrypted(mac_u64, pdid, cnt, plain, reg) => {
                let plain_slice = match &plain {
                    PlainBuf::Inline(arr, len) => &arr[..*len as usize],
                    PlainBuf::Heap(v) => v.as_slice(),
                };
                let objs = parse_mibeacon_objects_ref(plain_slice, false);
                let out = PyList::empty_bound(py);
                for (eid, edata) in objs {
                    if eid == 0 && edata.is_empty() {
                        break;
                    }
                    out.append((eid, PyBytes::new_bound(py, edata)))?;
                }
                Ok(Some((1, mac_u64, pdid, cnt, Some(out), reg)))
            }
        }
    }

    pub fn ingest_frame_and_check_new(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] proxy_id: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
        frame_bytes: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] rssi: i16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_ms: u64,
    ) -> bool {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .ingest_frame_and_check_new(proxy_id, mac, &frame_bytes, rssi, now_ms)
    }

    pub fn ingest_and_check_new(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] proxy_id: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] pkt_id: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] rssi: i16,
    ) -> bool {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .ingest_and_check_new(proxy_id, mac, pkt_id, rssi)
    }

    pub fn observe_rssi(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] proxy_id: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] rssi: i16,
    ) {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .observe_rssi(proxy_id, mac, rssi);
    }

    #[pyo3(signature = (mac, current_proxy = None, hysteresis_db = 5))]
    pub fn resolve_nearest_proxy(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u16>")] current_proxy: Option<u16>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] hysteresis_db: i16,
    ) -> Option<u16> {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .resolve_nearest_proxy(mac, current_proxy, hysteresis_db)
    }

    pub fn proxy_rssi_map(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) -> Vec<(u16, i32)> {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .proxy_rssi_map(mac)
    }

    #[pyo3(signature = (current_proxies = None, hysteresis_db = 5))]
    pub fn resolve_nearest_proxies(
        &self,
        current_proxies: Option<HashMap<u64, u16>>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] hysteresis_db: i16,
    ) -> Vec<(u64, u16, i32)> {
        let fx: Option<FxHashMap<u64, u16>> = current_proxies.map(|m| m.into_iter().collect());
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .resolve_nearest_proxies(fx.as_ref(), hysteresis_db)
    }

    #[pyo3(signature = (hysteresis_db = 5, current_proxies = None))]
    pub fn all_nearest_proxies(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] hysteresis_db: i16,
        current_proxies: Option<HashMap<u64, u16>>,
    ) -> Vec<(u64, u16, i32)> {
        let fx: Option<FxHashMap<u64, u16>> = current_proxies.map(|m| m.into_iter().collect());
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .resolve_nearest_proxies(fx.as_ref(), hysteresis_db)
    }

    pub fn decrypt_mibeacon<'py>(
        &self,
        py: Python<'py>,
        key: BytesLike,
        nonce: BytesLike,
        aad: BytesLike,
        ciphertext: BytesLike,
        tag: BytesLike,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        if key.len() != 16 || nonce.len() != 12 || tag.len() != 4 {
            return Ok(None);
        }
        let key16: &[u8; 16] = key.as_slice().try_into().unwrap();
        let out = maybe_allow_threads!(
            py,
            ciphertext.len(),
            aes128_ccm_decrypt(key16, &nonce, &aad, &ciphertext, &tag).ok()
        );
        Ok(out.map(|b| PyBytes::new_bound(py, &b)))
    }

    pub fn stats<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let st = self
            .state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .stats();
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "total_packets", st.total_packets);
        dict_set!(py, d, "duplicate_packets", st.duplicate_packets);
        dict_set!(py, d, "unique_packets", st.unique_packets);
        dict_set!(py, d, "tracked_devices", st.tracked_devices);
        dict_set!(py, d, "capacity", st.capacity);
        dict_set!(py, d, "pinned_devices", st.pinned_devices);
        dict_set!(py, d, "evicted_devices", st.evicted_devices);
        let rate = if st.total_packets > 0 {
            ((st.duplicate_packets as f64) * 1000.0 / (st.total_packets as f64)).round() / 10.0
        } else {
            0.0
        };
        dict_set!(py, d, "duplicate_intercept_rate_pct", rate);
        Ok(d)
    }

    pub fn reset(&self) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        st.inner.reset();
        st.mibeacon_keys.clear();
        if !st.tracked_set.is_empty() {
            st.tracked_set = Arc::new(FxHashSet::default());
        }
        st.tracked_enabled = false;
    }
}

#[pyfunction]
#[pyo3(signature = (raw, fallback_mac_u64 = 0))]
pub fn extract_fe95_dedup_fields(
    raw: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] fallback_mac_u64: u64,
) -> Option<(u16, u8, u16, u8, u64, u16, bool, bool, bool, bool, u16)> {
    rust_extract_fe95(&raw, fallback_mac_u64).map(|f| {
        (
            f.frame_ctrl,
            f.version,
            f.product_id,
            f.frame_cnt,
            f.mac_u64,
            f.pkt_id,
            f.encrypted,
            f.has_object,
            f.is_mesh,
            f.registered,
            f.mesh_info,
        )
    })
}

#[pyfunction]
#[pyo3(signature = (raw, bindkey, fallback_mac = None))]
pub fn parse_and_decrypt_mibeacon<'py>(
    py: Python<'py>,
    raw: BytesLike,
    bindkey: BytesLike,
    fallback_mac: Option<&str>,
) -> PyResult<Bound<'py, PyTuple>> {
    let (frame, plain, cnt) = maybe_allow_threads!(py, raw.len(), {
        (|| -> Result<_, String> {
            let f = parse_mibeacon(&raw, fallback_mac).map_err(|e| e.to_string())?;
            let (p, c) = decrypt_mibeacon_frame(&f, &bindkey).map_err(|e| e.to_string())?;
            Ok((f, p, c))
        })()
    })
    .map_err(PyValueError::new_err)?;
    let elems: [PyObject; 14] = [
        frame.version.into_py(py),
        frame.frame_ctrl.into_py(py),
        frame.product_id.into_py(py),
        frame.frame_cnt.into_py(py),
        frame.mac.into_py(py),
        frame.encrypted.into_py(py),
        frame.has_object.into_py(py),
        frame.is_mesh.into_py(py),
        frame.registered.into_py(py),
        frame.auth_mode.into_py(py),
        frame.capability.into_py(py),
        frame.mesh_info.into_py(py),
        PyBytes::new_bound(py, &plain).into_py(py),
        cnt.into_py(py),
    ];
    Ok(PyTuple::new_bound(py, elems))
}

#[pyfunction]
pub fn decrypt_mibeacon_v2_ctr<'py>(
    py: Python<'py>,
    key: BytesLike,
    nonce13: BytesLike,
    data: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    if key.len() != 16 || nonce13.len() != 13 {
        return Err(PyValueError::new_err("expected 16-byte key and 13-byte nonce"));
    }
    if data.len() > 65535 * 16 {
        return Err(PyValueError::new_err("MiBeacon v2 CTR payload exceeds 65535 AES blocks"));
    }
    let key16: &[u8; 16] = key.as_slice().try_into().unwrap();
    let n13: &[u8; 13] = nonce13.as_slice().try_into().unwrap();
    let plain = maybe_allow_threads!(py, data.len(), ccm_keystream_xor(key16, n13, &data));
    Ok(PyBytes::new_bound(py, &plain))
}

#[pyfunction]
#[pyo3(signature = (plain, stop_on_zero_len = true))]
pub fn parse_mibeacon_objects<'py>(
    py: Python<'py>,
    plain: BytesLike,
    stop_on_zero_len: bool,
) -> PyResult<Bound<'py, PyList>> {
    let items = rust_parse_objs(&plain, stop_on_zero_len);
    let out = PyList::empty_bound(py);
    for (eid, data) in items {
        out.append((eid, PyBytes::new_bound(py, &data)))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn has_relevant_ble_ad(raw: BytesLike) -> bool {
    rust_has_rel(&raw)
}

impl TrackedFilter {
    #[inline]
    fn contains(&self, addr: u64) -> bool {
        match self {
            Self::Small(v) => v.contains(&addr),
            Self::Set(s) => s.contains(&addr),
            Self::SharedSet(s) => s.contains(&addr),
        }
    }
}

fn extract_tracked_filter(obj: &Bound<'_, PyAny>) -> PyResult<Option<TrackedFilter>> {
    let hint = obj.len().unwrap_or(0).min(MAX_TRACKED_MACS);
    if hint > 16 {
        let mut set = FxHashSet::with_capacity_and_hasher(hint, Default::default());
        for item in obj.iter()? {
            set.insert(extract_mac_u64(&item?)?);
        }
        return Ok(if set.is_empty() { None } else { Some(TrackedFilter::Set(set)) });
    }
    let mut vec = Vec::with_capacity(hint);
    for item in obj.iter()? {
        vec.push(extract_mac_u64(&item?)?);
    }
    Ok(if vec.is_empty() {
        None
    } else if vec.len() > 16 {
        Some(TrackedFilter::Set(vec.into_iter().collect()))
    } else {
        Some(TrackedFilter::Small(vec))
    })
}

fn decode_esphome_advs_into_list<'py>(
    py: Python<'py>,
    payload: &[u8],
    relevant_only: bool,
    tracked: Option<&TrackedFilter>,
    out: &Bound<'py, PyList>,
) -> PyResult<()> {
    match tracked {
        None => {
            if payload.len() >= crate::py_util::GIL_RELEASE_MIN_BYTES {
                let items = py.allow_threads(|| decode_esphome_raw_advs_ref(payload, relevant_only));
                for adv in items {
                    out.append((
                        adv.address,
                        adv.rssi,
                        adv.address_type,
                        PyBytes::new_bound(py, adv.data),
                    ))?;
                }
            } else {
                let mut err: PyResult<()> = Ok(());
                for_each_esphome_raw_adv(payload, relevant_only, |adv| {
                    if err.is_ok() {
                        if let Err(e) = out.append((
                            adv.address,
                            adv.rssi,
                            adv.address_type,
                            PyBytes::new_bound(py, adv.data),
                        )) {
                            err = Err(e);
                        }
                    }
                });
                err?;
            }
        }
        Some(filter) => {
            if payload.len() >= crate::py_util::GIL_RELEASE_MIN_BYTES {
                let items = py.allow_threads(|| {
                    let mut kept = Vec::new();
                    for_each_esphome_raw_adv(payload, false, |adv| {
                        let keep = filter.contains(adv.address)
                            || (!relevant_only || (!adv.data.is_empty() && rust_has_rel(adv.data)));
                        if keep {
                            kept.push(adv);
                        }
                    });
                    kept
                });
                for adv in items {
                    out.append((
                        adv.address,
                        adv.rssi,
                        adv.address_type,
                        PyBytes::new_bound(py, adv.data),
                    ))?;
                }
            } else {
                let mut err: PyResult<()> = Ok(());
                for_each_esphome_raw_adv(payload, false, |adv| {
                    if err.is_ok() {
                        let keep = filter.contains(adv.address)
                            || (!relevant_only || (!adv.data.is_empty() && rust_has_rel(adv.data)));
                        if keep {
                            if let Err(e) = out.append((
                                adv.address,
                                adv.rssi,
                                adv.address_type,
                                PyBytes::new_bound(py, adv.data),
                            )) {
                                err = Err(e);
                            }
                        }
                    }
                });
                err?;
            }
        }
    }
    Ok(())
}

#[pyfunction]
#[pyo3(signature = (payload, relevant_only = false, tracked_u64s = None))]
pub fn decode_esphome_raw_advs<'py>(
    py: Python<'py>,
    payload: BytesLike,
    relevant_only: bool,
    tracked_u64s: Option<Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty_bound(py);
    let tracked = match tracked_u64s {
        Some(obj) if !obj.is_none() => extract_tracked_filter(&obj)?,
        _ => None,
    };
    decode_esphome_advs_into_list(py, &payload, relevant_only, tracked.as_ref(), &out)?;
    Ok(out)
}

#[pyfunction]
pub fn aes_ecb<'py>(py: Python<'py>, key: BytesLike, data: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    let key16 = crate::py_util::expect_16_bytes(&key, "AES-128-ECB key")?;
    if let Ok(b16) = <&[u8; 16]>::try_from(data.as_slice()) {
        let out = aes128_ecb_encrypt(key16, b16);
        return Ok(PyBytes::new_bound(py, &out));
    }
    let out = maybe_allow_threads!(py, data.len(), aes128_ecb_encrypt_raw(key16, &data))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn aes_cmac<'py>(py: Python<'py>, key: BytesLike, msg: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    let key16 = crate::py_util::expect_16_bytes(&key, "AES-CMAC key")?;
    let tag = maybe_allow_threads!(py, msg.len(), aes128_cmac(key16, &msg));
    Ok(PyBytes::new_bound(py, &tag))
}

#[pyfunction]
#[pyo3(signature = (key, nonce, aad, plaintext, tag_len = 4))]
pub fn aes_ccm_encrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    nonce: BytesLike,
    aad: BytesLike,
    plaintext: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] tag_len: usize,
) -> PyResult<(Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    let key16 = crate::py_util::expect_16_bytes(&key, "AES key")?;
    let (ct, tag) = maybe_allow_threads!(
        py,
        plaintext.len(),
        aes128_ccm_encrypt(key16, &nonce, &aad, &plaintext, tag_len)
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok((PyBytes::new_bound(py, &ct), PyBytes::new_bound(py, &tag)))
}

#[pyfunction]
pub fn aes_ccm_decrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    nonce: BytesLike,
    aad: BytesLike,
    ciphertext: BytesLike,
    tag: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let key16 = crate::py_util::expect_16_bytes(&key, "AES key")?;
    let pt = maybe_allow_threads!(
        py,
        ciphertext.len(),
        aes128_ccm_decrypt(key16, &nonce, &aad, &ciphertext, &tag)
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &pt))
}

#[pyfunction]
pub fn py_mesh_s1<'py>(py: Python<'py>, m: BytesLike) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &mesh_s1(&m))
}

#[pyfunction]
pub fn py_mesh_k1<'py>(py: Python<'py>, n: BytesLike, salt: BytesLike, p: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    let s16 = crate::py_util::expect_16_bytes(&salt, "salt")?;
    Ok(PyBytes::new_bound(py, &mesh_k1(&n, s16, &p)))
}

#[pyfunction]
#[pyo3(signature = (netkey, p = None))]
pub fn py_mesh_k2<'py>(
    py: Python<'py>,
    netkey: BytesLike,
    p: Option<BytesLike>,
) -> PyResult<(u8, Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    let k16 = crate::py_util::expect_16_bytes(&netkey, "netkey")?;
    let p_bytes = p.as_deref().unwrap_or(b"\x00");
    let (nid, enc, privk) = mesh_k2(k16, p_bytes);
    Ok((nid, PyBytes::new_bound(py, &enc), PyBytes::new_bound(py, &privk)))
}

#[pyfunction]
pub fn py_mesh_k3<'py>(py: Python<'py>, netkey: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    let k16 = crate::py_util::expect_16_bytes(&netkey, "netkey")?;
    Ok(PyBytes::new_bound(py, &mesh_k3(k16)))
}

#[pyfunction]
pub fn py_mesh_k4(appkey: BytesLike) -> PyResult<u8> {
    let k16 = crate::py_util::expect_16_bytes(&appkey, "appkey")?;
    Ok(mesh_k4(k16))
}

#[pyfunction]
pub fn py_derive_identity_key<'py>(py: Python<'py>, netkey: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    let k16 = crate::py_util::expect_16_bytes(&netkey, "netkey")?;
    Ok(PyBytes::new_bound(py, &derive_identity_key(k16)))
}

#[pyfunction]
pub fn py_derive_beacon_key<'py>(py: Python<'py>, netkey: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    let k16 = crate::py_util::expect_16_bytes(&netkey, "netkey")?;
    Ok(PyBytes::new_bound(py, &derive_beacon_key(k16)))
}

#[pyfunction]
pub fn verify_secure_network_beacon(
    beacon: BytesLike,
    network_id: BytesLike,
    beacon_key: BytesLike,
) -> Option<(u8, u32)> {
    if network_id.len() != 8 || beacon_key.len() != 16 {
        return None;
    }
    rust_verify_beacon(
        &beacon,
        network_id.as_slice().try_into().ok()?,
        beacon_key.as_slice().try_into().ok()?,
    )
}

#[pyfunction]
#[pyo3(signature = (msg_type, payload, mtu = 23))]
pub fn sar_encode<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] msg_type: u8,
    payload: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] mtu: usize,
) -> PyResult<Bound<'py, PyList>> {
    let chunks = rust_sar_encode(msg_type, &payload, mtu);
    let out = PyList::empty_bound(py);
    for c in chunks {
        out.append(PyBytes::new_bound(py, &c))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn rgb_to_hsl16(
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] r: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] g: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] b: u8,
) -> (u16, u16, u16) {
    rust_rgb_to_hsl16(r, g, b)
}

#[pyfunction]
#[pyo3(signature = (key, strict = false))]
pub fn expand_legacy_beaconkey<'py>(
    py: Python<'py>,
    key: BytesLike,
    strict: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = rust_expand_bkey(&key, strict).map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn is_placeholder_beaconkey(raw: BytesLike) -> bool {
    rust_is_ph_bkey(&raw)
}

#[inline]
fn format_mac_upper(mac: &[u8; 6]) -> String {
    const HEX: &[u8; 16] = b"0123456789ABCDEF";
    let mut buf = [b':'; 17];
    for i in 0..6 {
        let b = mac[i];
        buf[i * 3] = HEX[(b >> 4) as usize];
        buf[i * 3 + 1] = HEX[(b & 0x0F) as usize];
    }
    std::str::from_utf8(&buf).unwrap().to_owned()
}

#[inline]
fn mac6_to_u64(mac: &[u8; 6]) -> u64 {
    u64::from_be_bytes([0, 0, mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]])
}

#[inline]
pub(crate) fn adv_is_empty(adv: &ParsedHciAdv) -> bool {
    adv.local_name.is_none()
        && adv.service_data_16.is_empty()
        && adv.manufacturer_data.is_empty()
        && adv.service_uuids_16.is_empty()
        && adv.mesh_message.is_none()
        && adv.mesh_beacon.is_none()
        && adv.mesh_pb_adv.is_none()
}

pub(crate) fn parsed_hci_adv_to_py<'py>(
    py: Python<'py>,
    adv: &ParsedHciAdv,
) -> PyResult<(
    String,
    i16,
    u8,
    String,
    Bound<'py, PyDict>,
    Bound<'py, PyDict>,
    Bound<'py, PyList>,
    Bound<'py, PyList>,
)> {
    let svc = PyDict::new_bound(py);
    for (u16v, data) in &adv.service_data_16 {
        svc.set_item(*u16v, PyBytes::new_bound(py, data))?;
    }
    let mfr = PyDict::new_bound(py);
    for (cid, data) in &adv.manufacturer_data {
        mfr.set_item(*cid, PyBytes::new_bound(py, data))?;
    }
    let mesh_msgs = PyList::empty_bound(py);
    if let Some(ref mm) = adv.mesh_message {
        if mm.len() >= 14 {
            mesh_msgs.append(PyBytes::new_bound(py, mm))?;
        }
    }
    let mesh_bcns = PyList::empty_bound(py);
    if let Some(ref mb) = adv.mesh_beacon {
        if mb.len() >= 2 {
            mesh_bcns.append(PyBytes::new_bound(py, mb))?;
        }
    }
    let name = adv
        .local_name
        .as_deref()
        .map(|s| s.trim_matches(|c| c == '\0' || c == ' ').to_string())
        .unwrap_or_default();
    Ok((
        format_mac_upper(&adv.mac),
        adv.rssi as i16,
        adv.addr_type & 1,
        name,
        svc,
        mfr,
        mesh_msgs,
        mesh_bcns,
    ))
}

#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn parse_ble_ad_ltv<'py>(
    py: Python<'py>,
    raw_ad: BytesLike,
) -> PyResult<(
    String,
    Bound<'py, PyDict>,
    Bound<'py, PyDict>,
    Bound<'py, PyList>,
    Bound<'py, PyList>,
    Vec<u16>,
)> {
    let parsed = rust_parse_ble_ad_ltv(&raw_ad);
    let svc = PyDict::new_bound(py);
    for (u16v, data) in &parsed.service_data_16 {
        svc.set_item(*u16v, PyBytes::new_bound(py, data))?;
    }
    let mfr = PyDict::new_bound(py);
    for (cid, data) in &parsed.manufacturer_data {
        mfr.set_item(*cid, PyBytes::new_bound(py, data))?;
    }
    let mesh_msgs = PyList::empty_bound(py);
    if let Some(ref mm) = parsed.mesh_message {
        if mm.len() >= 14 {
            mesh_msgs.append(PyBytes::new_bound(py, mm))?;
        }
    }
    let mesh_bcns = PyList::empty_bound(py);
    if let Some(ref mb) = parsed.mesh_beacon {
        if mb.len() >= 2 {
            mesh_bcns.append(PyBytes::new_bound(py, mb))?;
        }
    }
    let name = parsed
        .local_name
        .as_deref()
        .map(|s| s.trim_matches(|c| c == '\0' || c == ' ').to_string())
        .unwrap_or_default();
    Ok((name, svc, mfr, mesh_msgs, mesh_bcns, parsed.service_uuids_16))
}

#[pyfunction]
#[pyo3(signature = (payload, filter_relevant = true))]
pub fn parse_hci_le_adv_reports<'py>(
    py: Python<'py>,
    payload: BytesLike,
    filter_relevant: bool,
) -> PyResult<Bound<'py, PyList>> {
    let items = maybe_allow_threads!(
        py,
        payload.len(),
        rust_parse_hci_le_adv_reports(&payload, filter_relevant)
    );
    let out = PyList::empty_bound(py);
    for adv in items {
        if adv.rssi == 127 || adv_is_empty(&adv) {
            continue;
        }
        out.append(parsed_hci_adv_to_py(py, &adv)?)?;
    }
    Ok(out)
}

#[pymethods]
impl PyHciTapDecoder {
    #[new]
    pub fn new() -> Self {
        Self {
            inner: Mutex::new(InnerHciTapDecoder::new()),
        }
    }

    pub fn feed<'py>(&self, py: Python<'py>, chunk: BytesLike) -> PyResult<Bound<'py, PyList>> {
        let frames = maybe_allow_threads!(
            py,
            chunk.len(),
            self.inner.lock().unwrap_or_else(|e| e.into_inner()).feed(&chunk)
        );
        let out = PyList::empty_bound(py);
        for f in frames {
            out.append(PyBytes::new_bound(py, &f))?;
        }
        Ok(out)
    }

    #[pyo3(signature = (chunk, filter_relevant = true))]
    pub fn feed_adv_reports<'py>(
        &self,
        py: Python<'py>,
        chunk: BytesLike,
        filter_relevant: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        let advs = maybe_allow_threads!(
            py,
            chunk.len(),
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .feed_adv_reports(&chunk, filter_relevant)
        );
        let out = PyList::empty_bound(py);
        for adv in advs {
            if adv.rssi == 127 || adv_is_empty(&adv) {
                continue;
            }
            out.append(parsed_hci_adv_to_py(py, &adv)?)?;
        }
        Ok(out)
    }

    #[pyo3(signature = (chunk, engine, proxy_id = 0, filter_relevant = true))]
    pub fn feed_to_engine<'py>(
        &self,
        py: Python<'py>,
        chunk: BytesLike,
        engine: &BleMeshEngine,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] proxy_id: u16,
        filter_relevant: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        let advs = py.allow_threads(|| {
            let advs = self
                .inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .feed_adv_reports(&chunk, filter_relevant);
            if proxy_id != 0 {
                let mut eng_st = engine.state.lock().unwrap_or_else(|e| e.into_inner());
                for adv in &advs {
                    if adv.rssi != 127 && !adv_is_empty(adv) {
                        eng_st
                            .inner
                            .observe_rssi(proxy_id, mac6_to_u64(&adv.mac), adv.rssi as i16);
                    }
                }
            }
            advs
        });
        let out = PyList::empty_bound(py);
        for adv in advs {
            if adv.rssi == 127 || adv_is_empty(&adv) {
                continue;
            }
            out.append(parsed_hci_adv_to_py(py, &adv)?)?;
        }
        Ok(out)
    }
}

#[pymethods]
impl PyMeshPduCodec {
    #[new]
    #[pyo3(signature = (net_key, app_key, iv_index = 0, uni_address = 1))]
    pub fn new(
        net_key: BytesLike,
        app_key: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] iv_index: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] uni_address: u16,
    ) -> PyResult<Self> {
        let nk: [u8; 16] = net_key
            .as_slice()
            .try_into()
            .map_err(|_| PyValueError::new_err("net_key must be 16 bytes"))?;
        let ak: [u8; 16] = app_key
            .as_slice()
            .try_into()
            .map_err(|_| PyValueError::new_err("app_key must be 16 bytes"))?;
        Ok(Self {
            keys: MeshKeySet::new(nk, ak, iv_index, uni_address),
            app_cipher: Aes128Enc::new((&ak).into()),
        })
    }

    pub fn set_iv_index(
        &mut self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] iv_index: u32,
    ) {
        self.keys.iv_index = iv_index;
    }

    #[getter]
    pub fn iv_index(&self) -> u32 {
        self.keys.iv_index
    }

    #[getter]
    pub fn nid(&self) -> u8 {
        self.keys.nid
    }

    #[getter]
    pub fn aid(&self) -> u8 {
        self.keys.aid
    }

    #[getter]
    pub fn network_id<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new_bound(py, &self.keys.network_id)
    }

    #[getter]
    pub fn beacon_key<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new_bound(py, &self.keys.beacon_key)
    }

    #[getter]
    pub fn enc_key<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new_bound(py, &self.keys.enc_key)
    }

    #[getter]
    pub fn priv_key<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new_bound(py, &self.keys.priv_key)
    }

    #[pyo3(signature = (ctl, ttl, seq, src, dst, transport_pdu, is_proxy_config = false, iv_index = None))]
    #[allow(clippy::too_many_arguments)]
    pub fn encrypt_network_pdu<'py>(
        &self,
        py: Python<'py>,
        ctl: bool,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] ttl: u8,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] seq: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] src: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] dst: u16,
        transport_pdu: BytesLike,
        is_proxy_config: bool,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u32>")] iv_index: Option<u32>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let pdu = if let Some(iv) = iv_index.filter(|&v| v != self.keys.iv_index) {
            let mut k = self.keys.clone();
            k.iv_index = iv;
            rust_encrypt_network_pdu(&k, ctl, ttl, seq, src, dst, &transport_pdu, is_proxy_config)
        } else {
            rust_encrypt_network_pdu(
                &self.keys,
                ctl,
                ttl,
                seq,
                src,
                dst,
                &transport_pdu,
                is_proxy_config,
            )
        }
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &pdu))
    }

    #[pyo3(signature = (pdu, is_proxy_config = false, iv_index = None))]
    #[allow(clippy::type_complexity)]
    pub fn decrypt_network_pdu<'py>(
        &self,
        py: Python<'py>,
        pdu: BytesLike,
        is_proxy_config: bool,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u32>")] iv_index: Option<u32>,
    ) -> Option<(u32, bool, u8, u32, u16, u16, Bound<'py, PyBytes>)> {
        let dec = if let Some(iv) = iv_index.filter(|&v| v != self.keys.iv_index) {
            let mut k = self.keys.clone();
            k.iv_index = iv;
            rust_decrypt_network_pdu(&k, &pdu, is_proxy_config)
        } else {
            rust_decrypt_network_pdu(&self.keys, &pdu, is_proxy_config)
        }?;
        Some((
            dec.iv_index,
            dec.ctl,
            dec.ttl,
            dec.seq,
            dec.src,
            dec.dst,
            PyBytes::new_bound(py, &dec.transport_pdu),
        ))
    }

    #[pyo3(signature = (iv_index, seq, src, dst, access, aszmic = 0, dev_key = None))]
    #[allow(clippy::too_many_arguments)]
    pub fn encrypt_access<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] iv_index: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] seq: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] src: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] dst: u16,
        access: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] aszmic: u8,
        dev_key: Option<BytesLike>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        if let Some(dk_raw) = dev_key {
            let dk: &[u8; 16] = dk_raw
                .as_slice()
                .try_into()
                .map_err(|_| PyValueError::new_err("dev_key must be 16 bytes"))?;
            let nonce = build_device_nonce(aszmic, seq, src, dst, iv_index);
            let tag_len = if aszmic != 0 { 8 } else { 4 };
            let (mut ct, tag) = maybe_allow_threads!(
                py,
                access.len(),
                aes128_ccm_encrypt(dk, &nonce, &[], &access, tag_len)
            )
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
            ct.extend_from_slice(&tag);
            return Ok(PyBytes::new_bound(py, &ct));
        }
        let ct = maybe_allow_threads!(
            py,
            access.len(),
            rust_encrypt_access_with_cipher(
                &self.app_cipher,
                iv_index,
                seq,
                src,
                dst,
                &access,
                aszmic,
            )
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &ct))
    }

    #[pyo3(signature = (iv_index, seq, src, dst, enc_access, aszmic = 0, dev_key = None))]
    #[allow(clippy::too_many_arguments)]
    pub fn decrypt_access<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] iv_index: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] seq: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] src: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] dst: u16,
        enc_access: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] aszmic: u8,
        dev_key: Option<BytesLike>,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        if let Some(dk_raw) = dev_key {
            let dk: &[u8; 16] = dk_raw
                .as_slice()
                .try_into()
                .map_err(|_| PyValueError::new_err("dev_key must be 16 bytes"))?;
            let tag_len = if aszmic != 0 { 8 } else { 4 };
            if enc_access.len() <= tag_len {
                return Ok(None);
            }
            let nonce = build_device_nonce(aszmic, seq, src, dst, iv_index);
            let split = enc_access.len() - tag_len;
            return Ok(maybe_allow_threads!(
                py,
                enc_access.len(),
                aes128_ccm_decrypt(
                    dk,
                    &nonce,
                    &[],
                    &enc_access[..split],
                    &enc_access[split..],
                )
            )
            .ok()
            .map(|pt| PyBytes::new_bound(py, &pt)));
        }
        Ok(maybe_allow_threads!(
            py,
            enc_access.len(),
            rust_decrypt_access_with_cipher(
                &self.app_cipher,
                iv_index,
                seq,
                src,
                dst,
                &enc_access,
                aszmic,
            )
        )
        .map(|pt| PyBytes::new_bound(py, &pt)))
    }

    pub fn verify_beacon(&mut self, beacon: BytesLike) -> Option<u32> {
        self.keys.verify_and_apply_beacon(&beacon)
    }

    pub fn matches_proxy_service_data(&self, service_data: BytesLike) -> bool {
        self.keys.matches_proxy_service_data(&service_data)
    }
}

#[pyfunction]
pub fn has_macos_ble() -> bool {
    cfg!(target_os = "macos")
}


#[pymethods]
impl MacosBleScanner {
    #[new]
    #[pyo3(signature = (timeout_ms = 5000))]
    pub fn new(
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] timeout_ms: u64,
    ) -> PyResult<Self> {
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
fn mutation_value_to_py(py: Python<'_>, val: &MutationValue) -> PyResult<PyObject> {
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
fn mutations_to_py_list<'py>(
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
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] dedup_capacity: usize,
    ) -> Self {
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
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] hysteresis_db: i16,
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
pub fn mesh_health_percentile(
    samples: Vec<f64>,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] pct: f64,
) -> PyResult<Option<f64>> {
    if samples.iter().any(|x| !x.is_finite()) {
        return Err(PyValueError::new_err("samples must be finite"));
    }
    Ok(mesh_core::health::percentile_slice(&samples, pct))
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
    #[pyo3(from_py_with = "crate::py_util::extract_opt_finite_f64_strict")] ema_interval: Option<f64>,
    passive_intervals: Vec<f64>,
    is_unknown_power: bool,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] packet_loss_rate: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] jitter_s: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] min_silence_timeout_s: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] max_silence_timeout_s: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] fallback_silence_timeout_s: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] unknown_silence_timeout_s: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] silence_multiplier: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] direct_jitter_max_s: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] fallback_jitter_max_s: f64,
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
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] packet_loss_rate: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] probe_timeout_s: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] min_probe_timeout_s: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] max_probe_timeout_s: f64,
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
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] min_silence_timeout_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] max_silence_timeout_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] fallback_silence_timeout_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] unknown_silence_timeout_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] ema_alpha: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] ema_min_interval_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] ema_max_interval_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] silence_multiplier: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] direct_jitter_max_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] fallback_jitter_max_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] probe_timeout_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] min_probe_timeout_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] max_probe_timeout_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] probe_max_retries: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] retry_backoff_base_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] offline_backoff_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] unverified_offline_timeout_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] battery_timeout_s: f64,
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
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] grace_until: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] jitter_s: f64,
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
    pub fn register_probe_candidate(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] siid: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] piid: u32,
        verified: bool,
    ) {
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

    pub fn record_beacon(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
    ) -> bool {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).record_beacon(did, now)
    }

    #[pyo3(signature = (did, now, rtt_ms = None, cmd = None))]
    pub fn record_trusted(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_finite_f64_strict")] rtt_ms: Option<f64>,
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
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
        cmd: Option<(u32, u32, bool)>,
    ) -> Option<bool> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record_probe_no_response(did, now, cmd)
    }

    pub fn evaluate_due(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
    ) -> (Vec<String>, Vec<String>) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).evaluate_due(now)
    }
}

#[pyfunction]
#[pyo3(signature = (data_type, payload, att_mtu = 23))]
pub fn rdt_pack_frames<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] data_type: u8,
    payload: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] att_mtu: usize,
) -> PyResult<Bound<'py, PyList>> {
    let frames = mesh_core::mesh_provision::try_rdt_pack_frames(data_type, &payload, att_mtu)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    let out = PyList::empty_bound(py);
    for f in frames {
        out.append(PyBytes::new_bound(py, &f))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn rdt_encode_ack<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] ack_code: u8,
) -> Bound<'py, PyBytes> {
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
pub fn decode_mibeacon_eid_proto<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] eid: u16,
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
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] ewma_alpha: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] stale_after_s: f64,
    ) -> Self {
        Self {
            inner: Mutex::new(mesh_core::health::ProxyLinkScorer::new(ewma_alpha, stale_after_s)),
        }
    }

    #[pyo3(signature = (device_id, proxy_id, rssi_dbm, room_hint = "", now_s = 0.0))]
    pub fn record_rx(
        &self,
        device_id: &str,
        proxy_id: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] rssi_dbm: i16,
        room_hint: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now_s: f64,
    ) {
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
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now_s: f64,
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
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] weak_rssi_dbm: f64,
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
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] reported_pct: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u16>")] voltage_mv: Option<u16>,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_finite_f32_strict")] ambient_temp_c: Option<f32>,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_finite_f32_strict")] drain_pct_per_day: Option<f32>,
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
        m.add_function(wrap_pyfunction!(decode_mibeacon_eid_proto, m)?)?;
        m.add_function(wrap_pyfunction!(proximity_normalize_proxy_key, m)?)?;
        m.add_function(wrap_pyfunction!(proximity_normalize_room_key, m)?)?;
        m.add_function(wrap_pyfunction!(proximity_canonicalize_room_name, m)?)?;
        m.add_function(wrap_pyfunction!(proximity_infer_nearest_room, m)?)?;
        m.add_function(wrap_pyfunction!(proximity_infer_proxy_room, m)?)?;
    }
    Ok(())
}
