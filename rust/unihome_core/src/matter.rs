use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use smartcore_matter::{
    check_udp_port, compute_manual_pairing_code, encode_qr_payload,
    generate_random_commissioning_credentials, is_weak_or_test_passcode, render_qr_svg,
    MatterBridgeConfig, MatterBridgeServer as InnerMatterServer, PairingBundle, PortStatus,
    MATTER_DEFAULT_PORT,
};
use smartcore_omni::DeviceStateSnapshot;

use crate::omni::OmniSwitchboard;
use crate::py_util::dict_set;

fn pairing_to_dict<'py>(py: Python<'py>, b: &PairingBundle) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "qr_code", &b.qr_code);
    dict_set!(py, d, "qr_svg", &b.qr_svg);
    dict_set!(py, d, "manual_code", &b.manual_code);
    dict_set!(py, d, "manual_code_21", &b.manual_code_21);
    dict_set!(py, d, "discriminator", b.discriminator);
    dict_set!(py, d, "passcode", b.passcode);
    dict_set!(py, d, "vendor_id", b.vendor_id);
    dict_set!(py, d, "product_id", b.product_id);
    dict_set!(py, d, "window_open", b.window_open);
    dict_set!(py, d, "window_expires_epoch_ms", b.window_expires_epoch_ms);
    Ok(d)
}

#[pyclass]
pub struct MatterBridgeServer {
    inner: InnerMatterServer,
}

#[pymethods]
impl MatterBridgeServer {
    #[new]
    pub fn new(py: Python<'_>, config_json: &str, switchboard: &OmniSwitchboard) -> PyResult<Self> {
        let sb_inner = switchboard.inner.clone();
        let sb_rt = switchboard.runtime.clone();
        let inner = crate::py_util::init_engine_from_json(
            py,
            || {
                serde_json::from_str::<MatterBridgeConfig>(config_json)
                    .map_err(|e| format!("invalid Matter config JSON: {e}"))
            },
            |cfg| {
                InnerMatterServer::new(cfg, sb_inner, sb_rt)
                    .map_err(|e| format!("Matter bridge init failed: {e}"))
            },
        )?;
        Ok(Self { inner })
    }

    pub fn start(&self, py: Python<'_>) -> PyResult<u16> {
        py.allow_threads(|| self.inner.start())
            .map_err(|e| PyRuntimeError::new_err(format!("Matter start failed: {e}")))
    }

    pub fn stop(&self, py: Python<'_>) {
        py.allow_threads(|| self.inner.stop());
    }

    pub fn set_devices_json(&self, py: Python<'_>, devices_json: &str) -> PyResult<()> {
        py.allow_threads(|| -> Result<(), String> {
            let devices: Vec<DeviceStateSnapshot> = serde_json::from_str(devices_json)
                .map_err(|e| format!("invalid devices JSON: {e}"))?;
            self.inner.set_devices(devices);
            Ok(())
        })
        .map_err(PyValueError::new_err)
    }

    #[pyo3(signature = (entity_ids=None))]
    pub fn sync_from_switchboard(&self, py: Python<'_>, entity_ids: Option<Vec<String>>) -> usize {
        py.allow_threads(|| self.inner.sync_from_switchboard(entity_ids.as_deref()))
    }

    #[pyo3(signature = (timeout_secs=300, passcode=20202021, discriminator=3840))]
    pub fn open_commissioning_window<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] timeout_secs: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] passcode: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] discriminator: u16,
    ) -> PyResult<Bound<'py, PyDict>> {
        let bundle = py
            .allow_threads(|| self.inner.open_commissioning_window(timeout_secs, passcode, discriminator))
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        pairing_to_dict(py, &bundle)
    }

    pub fn revoke_commissioning_window(&self, py: Python<'_>) {
        py.allow_threads(|| self.inner.revoke_commissioning_window());
    }

    pub fn list_fabrics<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let fabrics = py.allow_threads(|| self.inner.list_fabrics());
        let rows = PyList::empty_bound(py);
        for f in fabrics {
            let d = PyDict::new_bound(py);
            dict_set!(py, d, "fabric_index", f.fabric_index);
            dict_set!(py, d, "fabric_id", format!("0x{:016X}", f.fabric_id));
            dict_set!(py, d, "node_id", format!("0x{:016X}", f.node_id));
            dict_set!(py, d, "vendor_id", f.vendor_id);
            dict_set!(py, d, "label", &f.label);
            dict_set!(py, d, "compressed_fabric_id", &f.compressed_fabric_id_hex);
            rows.append(d)?;
        }
        Ok(rows)
    }

    pub fn remove_fabric(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] fabric_index: u8,
    ) -> PyResult<()> {
        py.allow_threads(|| self.inner.remove_fabric(fabric_index))
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    pub fn endpoint_id_for(&self, py: Python<'_>, entity_id: &str) -> Option<u16> {
        py.allow_threads(|| self.inner.endpoint_id_for(entity_id))
    }

    pub fn pairing_info<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let bundle = py.allow_threads(|| self.inner.pairing_info());
        pairing_to_dict(py, &bundle)
    }

    pub fn metrics<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let m = py.allow_threads(|| self.inner.metrics());
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "running", m.running);
        dict_set!(py, d, "listen_port", m.listen_port);
        dict_set!(py, d, "bridged_devices", m.bridged_devices);
        dict_set!(py, d, "commissioned_fabrics", m.commissioned_fabrics);
        dict_set!(py, d, "active_sessions", m.active_sessions);
        dict_set!(py, d, "active_subscriptions", m.active_subscriptions);
        dict_set!(py, d, "commissioning_window_open", m.commissioning_window_open);
        dict_set!(py, d, "rx_packets", m.rx_packets);
        dict_set!(py, d, "tx_packets", m.tx_packets);
        dict_set!(py, d, "commands_dispatched", m.commands_dispatched);
        dict_set!(py, d, "deltas_pushed", m.deltas_pushed);
        dict_set!(py, d, "mrp_retransmits", m.mrp_retransmits);
        dict_set!(py, d, "mrp_acks_sent", m.mrp_acks_sent);
        Ok(d)
    }
}

#[pyfunction]
#[pyo3(signature = (passcode, discriminator, vendor_id=0xFFF1, product_id=0x8000))]
pub fn matter_generate_pairing_py<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] passcode: u32,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] discriminator: u16,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] vendor_id: u16,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] product_id: u16,
) -> PyResult<Bound<'py, PyDict>> {
    let (manual, qr, svg) = py
        .allow_threads(|| -> Result<(String, String, String), String> {
            let manual = compute_manual_pairing_code(passcode, discriminator).map_err(|e| e.to_string())?;
            let qr = encode_qr_payload(vendor_id, product_id, discriminator, passcode, 0, 4).map_err(|e| e.to_string())?;
            let svg = render_qr_svg(&qr).map_err(|e| e.to_string())?;
            Ok((manual, qr, svg))
        })
        .map_err(PyValueError::new_err)?;
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "qr_code", qr);
    dict_set!(py, d, "qr_svg", svg);
    dict_set!(py, d, "manual_code", manual);
    dict_set!(py, d, "discriminator", discriminator);
    dict_set!(py, d, "passcode", passcode);
    dict_set!(py, d, "vendor_id", vendor_id);
    dict_set!(py, d, "product_id", product_id);
    Ok(d)
}

#[pyfunction]
#[pyo3(signature = (port=MATTER_DEFAULT_PORT))]
pub fn matter_check_udp_port_py<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] port: u16,
) -> PyResult<Bound<'py, PyDict>> {
    let st = py.allow_threads(|| check_udp_port(port));
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "port", port);
    match st {
        PortStatus::Available => {
            dict_set!(py, d, "status", "available");
            dict_set!(py, d, "conflict", false);
            dict_set!(py, d, "message", format!("UDP :{port} is available"));
        }
        PortStatus::InUse { detail } => {
            dict_set!(py, d, "status", "in_use");
            dict_set!(py, d, "conflict", true);
            dict_set!(py, d, "message", detail);
        }
        PortStatus::Error { detail } => {
            dict_set!(py, d, "status", "error");
            dict_set!(py, d, "conflict", true);
            dict_set!(py, d, "message", detail);
        }
    }
    Ok(d)
}


#[pyfunction]
pub fn matter_generate_random_credentials_py() -> (u16, u32) {
    generate_random_commissioning_credentials()
}

#[pyfunction]
pub fn matter_is_weak_passcode_py(
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] passcode: u32,
) -> bool {
    is_weak_or_test_passcode(passcode)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<MatterBridgeServer>()?;
    m.add_function(wrap_pyfunction!(matter_generate_pairing_py, m)?)?;
    m.add_function(wrap_pyfunction!(matter_check_udp_port_py, m)?)?;
    m.add_function(wrap_pyfunction!(matter_generate_random_credentials_py, m)?)?;
    m.add_function(wrap_pyfunction!(matter_is_weak_passcode_py, m)?)?;
    Ok(())
}
