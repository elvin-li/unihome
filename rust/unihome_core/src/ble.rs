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

mod part_1;
#[allow(unused_imports)]
use self::part_1::*;
pub use self::part_1::extract_fe95_dedup_fields;
pub use self::part_1::parse_and_decrypt_mibeacon;
pub use self::part_1::decrypt_mibeacon_v2_ctr;
pub use self::part_1::parse_mibeacon_objects;
pub use self::part_1::has_relevant_ble_ad;
pub use self::part_1::decode_esphome_raw_advs;
pub use self::part_1::aes_ecb;

mod part_2;
#[allow(unused_imports)]
use self::part_2::*;
pub use self::part_2::aes_cmac;
pub use self::part_2::aes_ccm_encrypt;
pub use self::part_2::aes_ccm_decrypt;
pub use self::part_2::py_mesh_s1;
pub use self::part_2::py_mesh_k1;
pub use self::part_2::py_mesh_k2;
pub use self::part_2::py_mesh_k3;
pub use self::part_2::py_mesh_k4;
pub use self::part_2::py_derive_identity_key;
pub use self::part_2::py_derive_beacon_key;
pub use self::part_2::verify_secure_network_beacon;
pub use self::part_2::sar_encode;
pub use self::part_2::rgb_to_hsl16;
pub use self::part_2::expand_legacy_beaconkey;
pub use self::part_2::is_placeholder_beaconkey;
pub(crate) use self::part_2::adv_is_empty;
pub(crate) use self::part_2::parsed_hci_adv_to_py;
pub use self::part_2::parse_ble_ad_ltv;
pub use self::part_2::parse_hci_le_adv_reports;
pub use self::part_2::has_macos_ble;

mod part_3;
#[allow(unused_imports)]
use self::part_3::*;
pub use self::part_3::bthome_parse_service_data;
pub use self::part_3::bthome_resolve_mac_be;
pub use self::part_3::mesh_health_percentile;
pub use self::part_3::mesh_health_silence_timeout;
pub use self::part_3::mesh_health_probe_timeout;

mod part_4;
#[allow(unused_imports)]
use self::part_4::*;
pub use self::part_4::rdt_pack_frames;
pub use self::part_4::rdt_encode_ack;
pub use self::part_4::encrypt_provision_data;
pub use self::part_4::decrypt_provision_data;
pub use self::part_4::compute_provision_auth;
pub use self::part_4::derive_provision_device_key;
#[cfg(feature = "mesh-runtime")]
pub use self::part_4::decode_mibeacon_eid;
#[cfg(feature = "mesh-runtime")]
pub use self::part_4::proximity_normalize_proxy_key;
#[cfg(feature = "mesh-runtime")]
pub use self::part_4::proximity_normalize_room_key;
#[cfg(feature = "mesh-runtime")]
pub use self::part_4::proximity_canonicalize_room_name;
#[cfg(feature = "mesh-runtime")]
pub use self::part_4::proximity_infer_nearest_room;
#[cfg(feature = "mesh-runtime")]
pub use self::part_4::proximity_infer_proxy_room;
pub use self::part_4::evaluate_coin_cell_health_py;
pub use self::part_4::normalize_passive_mac_py;
pub use self::part_4::decode_qingping_py;
pub use self::part_4::decode_atc_pvvx_py;
pub use self::part_4::decode_switchbot_py;
pub use self::part_4::decode_passive_ble_adv_py;
pub use self::part_4::decode_passive_ble_raw_ad_py;
pub use self::part_4::register;
