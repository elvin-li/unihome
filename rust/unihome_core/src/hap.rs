use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;
use smartcore_hap::{
    hap_setup_qr_svg, hap_setup_uri, parse_hap_storage_json, plan_hap_shards, Bytes,
    HapBridgeServer as InnerHapServer, HapEntityConfig, HapServerConfig, HapShardStrategy,
    HAP_MAX_ENTITIES_PER_BRIDGE,
};
use smartcore_omni::DeviceStateSnapshot;

use crate::omni::OmniSwitchboard;
use crate::py_util::dict_set;

#[pyclass]
pub struct HapBridgeServer {
    inner: InnerHapServer,
}

#[pymethods]
impl HapBridgeServer {
    #[new]
    pub fn new(py: Python<'_>, config_json: &str, switchboard: &OmniSwitchboard) -> PyResult<Self> {
        let sb_inner = switchboard.inner.clone();
        let sb_rt = switchboard.runtime.clone();
        let inner = crate::py_util::init_engine_from_json(
            py,
            || {
                serde_json::from_str::<HapServerConfig>(config_json)
                    .map_err(|e| format!("invalid HAP config JSON: {e}"))
            },
            |cfg| {
                InnerHapServer::new(cfg, sb_rt, sb_inner)
                    .map_err(|e| format!("HAP bridge init failed: {e}"))
            },
        )?;
        Ok(Self { inner })
    }

    pub fn start(&self, py: Python<'_>) -> PyResult<u16> {
        py.allow_threads(|| self.inner.start())
            .map_err(|e| PyRuntimeError::new_err(format!("HAP start failed: {e}")))
    }

    pub fn stop(&self, py: Python<'_>) {
        py.allow_threads(|| self.inner.stop());
    }

    pub fn update_devices_json(&self, py: Python<'_>, devices_json: &str) -> PyResult<()> {
        py.allow_threads(|| -> Result<(), String> {
            let devices: Vec<DeviceStateSnapshot> = serde_json::from_str(devices_json)
                .map_err(|e| format!("invalid devices JSON: {e}"))?;
            self.inner.update_devices(devices);
            Ok(())
        })
        .map_err(PyValueError::new_err)
    }

    #[pyo3(signature = (entity_ids=None))]
    pub fn sync_from_switchboard(&self, py: Python<'_>, entity_ids: Option<Vec<String>>) -> usize {
        py.allow_threads(|| self.inner.sync_from_switchboard(entity_ids.as_deref()))
    }

    pub fn set_entity_config_json(&self, py: Python<'_>, entity_config_json: &str) -> PyResult<bool> {
        py.allow_threads(|| -> Result<bool, String> {
            let cfg: std::collections::HashMap<String, HapEntityConfig> =
                serde_json::from_str(entity_config_json)
                    .map_err(|e| format!("invalid entity_config JSON: {e}"))?;
            Ok(self.inner.set_entity_config(cfg))
        })
        .map_err(PyValueError::new_err)
    }

    pub fn set_camera_snapshot(&self, py: Python<'_>, entity_id: &str, jpeg_bytes: crate::py_util::BytesLike) {
        let bytes = Bytes::from(jpeg_bytes.into_vec());
        py.allow_threads(|| self.inner.camera_cache().set_snapshot(entity_id, bytes));
    }

    pub fn export_state_json(&self, py: Python<'_>) -> PyResult<String> {
        let res = py.allow_threads(|| {
            let st = self.inner.export_state();
            serde_json::to_string(&st)
        });
        res.map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn setup_uri(&self, py: Python<'_>) -> PyResult<String> {
        py.allow_threads(|| self.inner.setup_uri())
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    pub fn setup_qr_svg(&self, py: Python<'_>) -> PyResult<String> {
        py.allow_threads(|| self.inner.setup_qr_svg())
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    pub fn mdns_record_json(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] port: u16,
    ) -> PyResult<String> {
        let res = py.allow_threads(|| {
            let rec = self.inner.mdns_record(port);
            serde_json::to_string(&rec)
        });
        res.map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn aid_for_entity(&self, py: Python<'_>, entity_id: &str) -> Option<u64> {
        py.allow_threads(|| self.inner.registry().aid_for_entity(entity_id))
    }

    pub fn set_state_persist_path(&self, py: Python<'_>, path: std::path::PathBuf) -> PyResult<()> {
        py.allow_threads(|| self.inner.set_state_persist_path(path))
            .map_err(|e| PyRuntimeError::new_err(format!("HAP persist path failed: {e}")))
    }

    pub fn take_state_dirty(&self) -> bool {
        self.inner.take_state_dirty()
    }

    pub fn take_mdns_dirty(&self) -> bool {
        self.inner.take_mdns_dirty()
    }

    pub fn bound_port(&self) -> u16 {
        self.inner.bound_port()
    }

    pub fn is_paired(&self) -> bool {
        self.inner.is_paired()
    }

    pub fn pairing_generation(&self) -> u64 {
        self.inner.pairing_generation()
    }

    pub fn mdns_generation(&self) -> u64 {
        self.inner.mdns_generation()
    }

    pub fn metrics<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let m = py.allow_threads(|| self.inner.metrics());
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "active_sessions", m.active_sessions);
        dict_set!(py, d, "encrypted_sessions", m.encrypted_sessions);
        dict_set!(py, d, "paired_clients_count", m.paired_clients_count);
        dict_set!(py, d, "accessory_count", m.accessory_count);
        dict_set!(py, d, "config_version", m.config_version);
        dict_set!(py, d, "http_requests", m.http_requests);
        dict_set!(py, d, "accessories_requests", m.accessories_requests);
        dict_set!(py, d, "characteristic_gets", m.characteristic_gets);
        dict_set!(py, d, "characteristic_puts", m.characteristic_puts);
        dict_set!(py, d, "coalesced_commands", m.coalesced_commands);
        dict_set!(py, d, "events_sent", m.events_sent);
        dict_set!(py, d, "pair_setups_completed", m.pair_setups_completed);
        dict_set!(py, d, "pair_verifies_completed", m.pair_verifies_completed);
        dict_set!(py, d, "resource_requests", m.resource_requests);
        Ok(d)
    }
}

#[pyfunction]
#[pyo3(signature = (raw_state_json, raw_aids_json=None, raw_iids_json=None))]
pub fn hap_parse_storage_py(
    py: Python<'_>,
    raw_state_json: &str,
    raw_aids_json: Option<&str>,
    raw_iids_json: Option<&str>,
) -> PyResult<String> {
    py.allow_threads(|| {
        let imp = parse_hap_storage_json(raw_state_json, raw_aids_json, raw_iids_json)
            .map_err(|e| PyValueError::new_err(format!("parse HAP storage failed: {e}")))?;
        serde_json::to_string(&imp).map_err(|e| PyRuntimeError::new_err(e.to_string()))
    })
}

#[pyfunction]
pub fn hap_setup_uri_py(
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] category: u8,
    setup_code: &str,
    setup_id: &str,
) -> PyResult<String> {
    hap_setup_uri(category, setup_code, setup_id).map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
pub fn hap_setup_qr_svg_py(uri: &str) -> PyResult<String> {
    hap_setup_qr_svg(uri).map_err(|e| PyValueError::new_err(e.to_string()))
}


#[pyfunction]
#[pyo3(signature = (base_bridge_name, base_mac, base_setup_id, devices_json, pinned_aids_json = "{}", strategy = "preserve_single_then_domain", max_per_bridge = HAP_MAX_ENTITIES_PER_BRIDGE))]
pub fn hap_plan_shards_py(
    py: Python<'_>,
    base_bridge_name: &str,
    base_mac: &str,
    base_setup_id: &str,
    devices_json: &str,
    pinned_aids_json: &str,
    strategy: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_per_bridge: usize,
) -> PyResult<String> {
    py.allow_threads(|| {
        let devices: Vec<DeviceStateSnapshot> = serde_json::from_str(devices_json)
            .map_err(|e| PyValueError::new_err(format!("invalid devices JSON: {e}")))?;
        let pinned: std::collections::HashMap<String, u64> = if pinned_aids_json.trim().is_empty() {
            std::collections::HashMap::new()
        } else {
            serde_json::from_str(pinned_aids_json)
                .map_err(|e| PyValueError::new_err(format!("invalid pinned_aids JSON: {e}")))?
        };
        let strat = match strategy {
            "by_domain_group" => HapShardStrategy::ByDomainGroup,
            "by_room" => HapShardStrategy::ByRoom,
            _ => HapShardStrategy::PreserveSingleThenDomain,
        };
        let shards = plan_hap_shards(
            base_bridge_name,
            base_mac,
            base_setup_id,
            &devices,
            &pinned,
            strat,
            max_per_bridge,
        );
        serde_json::to_string(&shards).map_err(|e| PyRuntimeError::new_err(e.to_string()))
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<HapBridgeServer>()?;
    m.add_function(wrap_pyfunction!(hap_parse_storage_py, m)?)?;
    m.add_function(wrap_pyfunction!(hap_setup_uri_py, m)?)?;
    m.add_function(wrap_pyfunction!(hap_setup_qr_svg_py, m)?)?;
    m.add_function(wrap_pyfunction!(hap_plan_shards_py, m)?)?;
    Ok(())
}
