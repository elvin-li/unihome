mod events;
use std::net::{IpAddr, SocketAddr};

use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
use smartcore_omni::{
    IoEvent, LinkEndpointConfig, MiioPeerConfig, MqttPropDiffMode, MqttTlsMode,
    SmartCoreIoHub as InnerIoHub, SmartCoreRuntime, UdpPollConfig, WsOutCmd,
};

use crate::ble::adv_is_empty;
use crate::omni::OmniSwitchboard;
use crate::py_util::{dict_set, extract_mac_u64, BytesLike, MAX_TRACKED_MACS};

#[pyclass(name = "SmartCoreIoHub")]
#[derive(Clone)]
pub struct PySmartCoreIoHub {
    inner: InnerIoHub,
    owns_runtime: Option<SmartCoreRuntime>,
}

#[pymethods]
impl PySmartCoreIoHub {
    #[new]
    #[pyo3(signature = (switchboard = None, dedup_ttl_ms = 1500, coalesce_ms = 15))]
    pub fn new(
        switchboard: Option<&OmniSwitchboard>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] dedup_ttl_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] coalesce_ms: u64,
    ) -> Self {
        let (runtime, owns_runtime) = match switchboard {
            Some(sb) => (sb.runtime.clone(), None),
            None => {
                let rt = SmartCoreRuntime::new();
                (rt.clone(), Some(rt))
            }
        };
        Self {
            inner: InnerIoHub::new(runtime, dedup_ttl_ms, coalesce_ms),
            owns_runtime,
        }
    }

    pub fn wakeup_fd(&self) -> Option<i32> {
        self.inner.wakeup_fd()
    }

    pub fn drain_wakeup(&self) {
        self.inner.drain_wakeup();
    }

    #[pyo3(signature = (max_items = 256))]
    pub fn drain_events<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_items: usize,
    ) -> PyResult<Bound<'py, PyList>> {
        if max_items == 0 {
            return Ok(PyList::empty_bound(py));
        }
        let cap = max_items;
        let events = py.allow_threads(|| {
            let mut kept = Vec::with_capacity(cap.min(256));
            for _ in 0..64 {
                if kept.len() >= cap {
                    break;
                }
                let need = cap - kept.len();
                let batch = self.inner.drain_events(need);
                if batch.is_empty() {
                    break;
                }
                for ev in batch {
                    if let IoEvent::HciAdv { ref adv, .. } = ev {
                        if adv.rssi == 127 || adv_is_empty(adv) {
                            continue;
                        }
                    }
                    kept.push(ev);
                }
            }
            kept
        });
        events::events_to_py_list(py, events)
    }

    pub fn set_tracked_macs(&self, py: Python<'_>, macs: &Bound<'_, PyAny>) -> PyResult<()> {
        let cap = macs.len().unwrap_or(0).min(MAX_TRACKED_MACS);
        let mut buf = Vec::with_capacity(cap);
        for item in macs.iter()? {
            if buf.len() >= MAX_TRACKED_MACS {
                break;
            }
            buf.push(extract_mac_u64(&item?)?);
        }
        py.allow_threads(|| self.inner.set_tracked_macs(&buf));
        Ok(())
    }

    pub fn set_allow_untracked(&self, allow: bool) {
        self.inner.set_allow_untracked(allow);
    }

    pub fn set_allow_discovery_ads(&self, allow: bool) {
        self.inner.set_allow_discovery_ads(allow);
    }

    #[pyo3(signature = (max_age_ms = 180000))]
    pub fn rssi_snapshot<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] max_age_ms: u64,
    ) -> PyResult<Bound<'py, PyList>> {
        let snap = py.allow_threads(|| self.inner.rssi_snapshot(max_age_ms));
        let mut out_items: Vec<PyObject> = Vec::with_capacity(snap.len());
        for (mac, sid, rssi, age_ms, count) in snap {
            let tup = PyTuple::new_bound(
                py,
                &[
                    mac.into_py(py),
                    sid.into_py(py),
                    rssi.into_py(py),
                    age_ms.into_py(py),
                    count.into_py(py),
                ],
            );
            out_items.push(tup.into_py(py));
        }
        Ok(PyList::new_bound(py, out_items))
    }

    pub fn ingest_external_ble(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] source_id: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] rssi: i32,
        raw_ad: BytesLike,
    ) -> bool {
        py.allow_threads(|| self.inner.ingest_external_ble(source_id, mac, rssi, &raw_ad))
    }

    pub fn esphome_rtt_ms(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
    ) -> Option<f64> {
        py.allow_threads(|| self.inner.esphome_rtt_ms(conn_id))
    }

    #[pyo3(signature = (conn_id, host, port, noise_psk = None, connect_timeout_ms = 10000))]
    pub fn open_esphome(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        host: String,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] port: u16,
        noise_psk: Option<String>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] connect_timeout_ms: u64,
    ) -> PyResult<()> {
        py.allow_threads(|| {
            self.inner
                .open_esphome(conn_id, host, port, noise_psk, connect_timeout_ms)
        })
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn send_esphome(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] msg_type: u32,
        payload: BytesLike,
    ) -> PyResult<()> {
        let data = payload.into_vec();
        py.allow_threads(|| self.inner.send_esphome(conn_id, msg_type, data))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn close_esphome(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
    ) {
        py.allow_threads(|| self.inner.close_esphome(conn_id));
    }

    #[pyo3(signature = (tap_id, host, port, auth_token = None, heartbeat_timeout_ms = 90000))]
    pub fn open_hci_tap_tcp(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] tap_id: u64,
        host: String,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] port: u16,
        auth_token: Option<String>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] heartbeat_timeout_ms: u64,
    ) -> PyResult<()> {
        py.allow_threads(|| {
            self.inner
                .open_hci_tap_tcp(tap_id, host, port, auth_token, heartbeat_timeout_ms)
        })
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn send_hci_tap(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] tap_id: u64,
        data: BytesLike,
    ) -> PyResult<()> {
        let buf = data.into_vec();
        py.allow_threads(|| self.inner.send_hci_tap(tap_id, buf))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    #[pyo3(signature = (tap_id, raw_fd, initial_bytes = None, heartbeat_timeout_ms = 75000))]
    pub fn attach_hci_tap_fd(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] tap_id: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] raw_fd: i32,
        initial_bytes: Option<BytesLike>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] heartbeat_timeout_ms: u64,
    ) -> PyResult<()> {
        #[cfg(unix)]
        {
            if raw_fd < 0 {
                return Err(pyo3::exceptions::PyValueError::new_err("invalid raw_fd (< 0)"));
            }
            // Duplicate with F_DUPFD_CLOEXEC so Python always retains ownership of `raw_fd`
            // and closes it cleanly regardless of errors.
            let dup_fd = unsafe { libc::fcntl(raw_fd, libc::F_DUPFD_CLOEXEC, 3) };
            if dup_fd < 0 {
                return Err(std::io::Error::last_os_error().into());
            }
            let init = initial_bytes.map(|b| b.into_vec()).unwrap_or_default();
            py.allow_threads(|| {
                self.inner
                    .attach_hci_tap_fd(tap_id, dup_fd, init, heartbeat_timeout_ms)
            })
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
        }
        #[cfg(not(unix))]
        {
            let _ = (py, tap_id, raw_fd, initial_bytes, heartbeat_timeout_ms);
            Err(PyRuntimeError::new_err("HCI tap requires Unix"))
        }
    }

    pub fn close_hci_tap(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] tap_id: u64,
    ) {
        py.allow_threads(|| self.inner.close_hci_tap(tap_id));
    }

    #[pyo3(signature = (
        conn_id,
        host,
        port,
        tls_mode = "plain",
        cert_pem = None,
        key_pem = None,
        pins_sha256 = None,
        sni_host = None,
        connect_timeout_ms = 5000,
        protocol_version = 4,
        max_packet = 1048576,
        keepalive_ms = 60000,
        ping_tick_ms = 30000,
        ping_idle_ms = None,
        dead_after_ms = None,
        ack_timeout_ms = 5000,
    ))]
    #[allow(clippy::too_many_arguments)]
    pub fn open_mqtt(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        host: String,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] port: u16,
        tls_mode: &str,
        cert_pem: Option<BytesLike>,
        key_pem: Option<BytesLike>,
        pins_sha256: Option<&Bound<'_, PyAny>>,
        sni_host: Option<String>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] connect_timeout_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] protocol_version: u8,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_packet: usize,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] keepalive_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] ping_tick_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] ping_idle_ms: Option<u64>,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] dead_after_ms: Option<u64>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] ack_timeout_ms: u64,
    ) -> PyResult<()> {
        let mode = match tls_mode {
            "plain" => MqttTlsMode::Plain,
            "system" => MqttTlsMode::SystemTls,
            "pinned_mtls" => {
                let c = cert_pem
                    .ok_or_else(|| PyValueError::new_err("pinned_mtls requires cert_pem"))?
                    .into_vec();
                let k = key_pem
                    .ok_or_else(|| PyValueError::new_err("pinned_mtls requires key_pem"))?
                    .into_vec();
                let raw_pins = pins_sha256
                    .ok_or_else(|| PyValueError::new_err("pinned_mtls requires pins_sha256"))?;
                let mut pins = Vec::new();
                for item in raw_pins.iter()? {
                    let obj = item?;
                    let pin_bytes: [u8; 32] = if let Ok(s) = obj.extract::<String>() {
                        let cleaned = s.trim();
                        if cleaned.len() != 64 || !cleaned.bytes().all(|b| b.is_ascii_hexdigit()) {
                            return Err(PyValueError::new_err("invalid SHA-256 hex pin"));
                        }
                        let mut out = [0u8; 32];
                        for (idx, chunk) in cleaned.as_bytes().as_chunks::<2>().0.iter().enumerate() {
                            let h = std::str::from_utf8(chunk)
                                .map_err(|_| PyValueError::new_err("invalid hex pin"))?;
                            out[idx] = u8::from_str_radix(h, 16)
                                .map_err(|_| PyValueError::new_err("invalid hex pin"))?;
                        }
                        out
                    } else {
                        let b = obj.extract::<BytesLike>()?;
                        b.as_slice()
                            .try_into()
                            .map_err(|_| PyValueError::new_err("SHA-256 pin must be 32 bytes"))?
                    };
                    pins.push(pin_bytes);
                }
                if pins.is_empty() {
                    return Err(PyValueError::new_err("pins_sha256 cannot be empty"));
                }
                MqttTlsMode::PinnedMtls {
                    cert_pem: c,
                    key_pem: k,
                    pins_sha256: pins,
                }
            }
            other => {
                return Err(PyValueError::new_err(format!(
                    "unsupported mqtt tls_mode {other:?}"
                )))
            }
        };
        py.allow_threads(|| {
            self.inner.open_mqtt(
                conn_id,
                host,
                port,
                mode,
                sni_host,
                connect_timeout_ms,
                protocol_version,
                max_packet,
                keepalive_ms,
                ping_tick_ms,
                ping_idle_ms,
                dead_after_ms,
                ack_timeout_ms,
            )
        })
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn send_mqtt(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        data: BytesLike,
    ) -> PyResult<()> {
        let buf = data.into_vec();
        py.allow_threads(|| self.inner.send_mqtt(conn_id, buf))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn close_mqtt(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
    ) {
        py.allow_threads(|| self.inner.close_mqtt(conn_id));
    }

    #[pyo3(signature = (
        conn_id,
        mode = "off",
        client_id = "",
        local_bus = false,
        eligible_dids = None,
        excluded_dids = None,
    ))]
    pub fn mqtt_set_prop_diff(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        mode: &str,
        client_id: &str,
        local_bus: bool,
        eligible_dids: Option<&Bound<'_, PyAny>>,
        excluded_dids: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<()> {
        let parsed_mode = match mode {
            "off" => MqttPropDiffMode::Off,
            "cloud_mqtt" => MqttPropDiffMode::CloudMqtt,
            "gateway_root" => MqttPropDiffMode::GatewayRoot,
            "central_mips" => MqttPropDiffMode::CentralMips {
                client_id: client_id.to_string(),
                local_bus,
            },
            other => {
                return Err(PyValueError::new_err(format!(
                    "unsupported mqtt prop_diff mode {other:?}"
                )))
            }
        };
        let mut eligible = Vec::new();
        if let Some(seq) = eligible_dids {
            for item in seq.iter()? {
                eligible.push(item?.extract::<String>()?);
            }
        }
        let mut excluded = Vec::new();
        if let Some(seq) = excluded_dids {
            for item in seq.iter()? {
                excluded.push(item?.extract::<String>()?);
            }
        }
        py.allow_threads(|| {
            self.inner
                .mqtt_set_prop_diff(conn_id, parsed_mode, eligible, excluded)
        })
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn mqtt_invalidate_prop(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] siid: i32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] piid: i32,
    ) {
        py.allow_threads(|| self.inner.mqtt_invalidate_prop(conn_id, did, siid, piid));
    }

    pub fn mqtt_clear_prop_diff(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
    ) {
        py.allow_threads(|| self.inner.mqtt_clear_prop_diff(conn_id));
    }

    pub fn mqtt_rtt_ms(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
    ) -> Option<f64> {
        py.allow_threads(|| self.inner.mqtt_rtt_ms(conn_id))
    }

    #[pyo3(signature = (conn_id, host, port, connect_timeout_ms = 5000))]
    pub fn open_tcp(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        host: String,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] port: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] connect_timeout_ms: u64,
    ) -> PyResult<()> {
        py.allow_threads(|| self.inner.open_tcp(conn_id, host, port, connect_timeout_ms))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn send_tcp(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        data: BytesLike,
    ) -> PyResult<()> {
        let buf = data.into_vec();
        py.allow_threads(|| self.inner.send_tcp(conn_id, buf))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn close_tcp(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
    ) {
        py.allow_threads(|| self.inner.close_tcp(conn_id));
    }

    pub fn open_udp(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] sock_id: u64,
        host: String,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] port: u16,
    ) -> PyResult<()> {
        py.allow_threads(|| self.inner.open_udp(sock_id, host, port))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    #[pyo3(signature = (sock_id, data, expect_reply = false))]
    pub fn send_udp(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] sock_id: u64,
        data: BytesLike,
        expect_reply: bool,
    ) -> PyResult<()> {
        let buf = data.into_vec();
        py.allow_threads(|| self.inner.send_udp(sock_id, buf, expect_reply))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    #[pyo3(signature = (
        sock_id,
        dedup_enabled = false,
        interval_ms = None,
        primary_payload = None,
        secondary_every = 0,
        secondary_payload = None,
        probe_timeout_ms = 1000,
        max_failures = 3,
    ))]
    #[allow(clippy::too_many_arguments)]
    pub fn configure_udp_poll(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] sock_id: u64,
        dedup_enabled: bool,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] interval_ms: Option<u64>,
        primary_payload: Option<BytesLike>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] secondary_every: u32,
        secondary_payload: Option<BytesLike>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] probe_timeout_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] max_failures: u32,
    ) -> PyResult<()> {
        let poll = interval_ms.map(|iv| UdpPollConfig {
            interval_ms: iv,
            primary_payload: primary_payload
                .map(|b| b.into_vec())
                .unwrap_or_default(),
            secondary_every,
            secondary_payload: secondary_payload
                .map(|b| b.into_vec())
                .unwrap_or_default(),
            probe_timeout_ms,
            max_failures,
        });
        py.allow_threads(|| self.inner.configure_udp_poll(sock_id, dedup_enabled, poll))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn close_udp(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] sock_id: u64,
    ) {
        py.allow_threads(|| self.inner.close_udp(sock_id));
    }

    pub fn udp_rtt_ms(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] sock_id: u64,
    ) -> Option<f64> {
        py.allow_threads(|| self.inner.udp_rtt_ms(sock_id))
    }

    #[pyo3(signature = (
        conn_id,
        host,
        port,
        path = "/",
        psk_identity = None,
        psk_bytes = None,
        sni_host = None,
        connect_timeout_ms = 8000,
        max_message_bytes = 4194304,
    ))]
    #[allow(clippy::too_many_arguments)]
    pub fn open_ws(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        host: String,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] port: u16,
        path: &str,
        psk_identity: Option<String>,
        psk_bytes: Option<BytesLike>,
        sni_host: Option<String>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] connect_timeout_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_message_bytes: usize,
    ) -> PyResult<()> {
        let psk = psk_bytes.map(|b| b.into_vec());
        let path_owned = path.to_string();
        py.allow_threads(|| {
            self.inner.open_ws(
                conn_id,
                host,
                port,
                path_owned,
                psk_identity,
                psk,
                sni_host,
                connect_timeout_ms,
                max_message_bytes,
            )
        })
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    #[pyo3(signature = (conn_id, kind, data = None))]
    pub fn send_ws(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        kind: &str,
        data: Option<BytesLike>,
    ) -> PyResult<()> {
        let raw = data.map(|b| b.into_vec()).unwrap_or_default();
        let cmd = match kind {
            "text" => WsOutCmd::Text(raw),
            "binary" => WsOutCmd::Binary(raw),
            "ping" => WsOutCmd::Ping(raw),
            "pong" => WsOutCmd::Pong(raw),
            "close" => WsOutCmd::Close,
            other => {
                return Err(PyValueError::new_err(format!(
                    "unsupported ws send kind {other:?}"
                )))
            }
        };
        py.allow_threads(|| self.inner.send_ws(conn_id, cmd))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn close_ws(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
    ) {
        py.allow_threads(|| self.inner.close_ws(conn_id));
    }

    pub fn ws_rtt_ms(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
    ) -> Option<f64> {
        py.allow_threads(|| self.inner.ws_rtt_ms(conn_id))
    }


    #[pyo3(signature = (
        conn_id,
        is_unix,
        address,
        port = 0,
        is_local = true,
        key = None,
        client_name = "unihome",
        connect_timeout_ms = 1000,
        keepalive_ms = 15000,
        write_timeout_ms = 5000,
    ))]
    #[allow(clippy::too_many_arguments)]
    pub fn open_link(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        is_unix: bool,
        address: String,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] port: u16,
        is_local: bool,
        key: Option<BytesLike>,
        client_name: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] connect_timeout_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] keepalive_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] write_timeout_ms: u64,
    ) -> PyResult<()> {
        let cfg = LinkEndpointConfig {
            is_unix,
            address,
            port,
            is_local,
            key: key.map(|b| b.into_vec()).unwrap_or_default(),
            client_name: client_name.to_string(),
            connect_timeout_ms,
            keepalive_ms,
            write_timeout_ms,
        };
        py.allow_threads(|| self.inner.open_link(conn_id, cfg))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn send_link(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        inner: BytesLike,
    ) -> PyResult<()> {
        let raw = inner.into_vec();
        py.allow_threads(|| self.inner.send_link(conn_id, raw))
            .map_err(|e| {
                if e.downcast_ref::<std::io::Error>()
                    .is_some_and(|ioe| ioe.kind() == std::io::ErrorKind::WouldBlock)
                {
                    pyo3::exceptions::PyBlockingIOError::new_err(e.to_string())
                } else {
                    PyRuntimeError::new_err(e.to_string())
                }
            })
    }

    #[pyo3(signature = (conn_id, graceful_bye = true))]
    pub fn close_link(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        graceful_bye: bool,
    ) {
        py.allow_threads(|| self.inner.close_link(conn_id, graceful_bye));
    }

    pub fn link_set_prop_diff(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        enabled: bool,
    ) -> PyResult<()> {
        py.allow_threads(|| self.inner.link_set_prop_diff(conn_id, enabled))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    #[pyo3(signature = (conn_id, siid, piid, dev_ref = None, did = None))]
    pub fn link_invalidate_prop(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i64>")] siid: i64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i64>")] piid: i64,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<i64>")] dev_ref: Option<i64>,
        did: Option<&str>,
    ) {
        let did_owned = did.map(str::to_string);
        py.allow_threads(|| {
            self.inner
                .link_invalidate_prop(conn_id, dev_ref, did_owned.as_deref(), siid, piid)
        });
    }

    pub fn link_clear_prop_diff(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
    ) {
        py.allow_threads(|| self.inner.link_clear_prop_diff(conn_id));
    }

    pub fn link_rtt_ms(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] conn_id: u64,
    ) -> Option<f64> {
        py.allow_threads(|| self.inner.link_rtt_ms(conn_id))
    }

    #[pyo3(signature = (bus_id, bind_host = "0.0.0.0", port = 0, subscriber = None))]
    pub fn open_miio_bus(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] bus_id: u64,
        bind_host: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] port: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] subscriber: Option<
            u64,
        >,
    ) -> PyResult<(String, u16)> {
        let host_owned = bind_host.to_string();
        let addr = py
            .allow_threads(|| self.inner.open_miio_bus(bus_id, host_owned, port, subscriber))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
        Ok((addr.ip().to_string(), addr.port()))
    }

    pub fn close_miio_bus(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] bus_id: u64,
    ) {
        py.allow_threads(|| self.inner.close_miio_bus(bus_id));
    }

    pub fn miio_local_addr(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] bus_id: u64,
    ) -> Option<(String, u16)> {
        py.allow_threads(|| self.inner.miio_local_addr(bus_id))
            .map(|a| (a.ip().to_string(), a.port()))
    }

    #[pyo3(signature = (
        bus_id,
        did,
        did_int,
        host,
        port,
        token,
        auto_ack_uplink = true,
        prop_diff_enabled = true,
    ))]
    #[allow(clippy::too_many_arguments)]
    pub fn miio_upsert_peer(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] bus_id: u64,
        did: String,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] did_int: u64,
        host: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] port: u16,
        token: BytesLike,
        auto_ack_uplink: bool,
        prop_diff_enabled: bool,
    ) -> PyResult<()> {
        let tok = *crate::py_util::expect_16_bytes(token.as_slice(), "MiIO token")?;
        let ip: IpAddr = host
            .trim()
            .trim_start_matches('[')
            .trim_end_matches(']')
            .parse()
            .map_err(|e| PyValueError::new_err(format!("invalid MiIO peer IP {host:?}: {e}")))?;
        let cfg = MiioPeerConfig {
            did,
            did_int,
            addr: SocketAddr::new(ip, port),
            token: tok,
            auto_ack_uplink,
            prop_diff_enabled,
        };
        py.allow_threads(|| self.inner.miio_upsert_peer(bus_id, cfg))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn miio_remove_peer(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] bus_id: u64,
        did: &str,
    ) {
        py.allow_threads(|| self.inner.miio_remove_peer(bus_id, did));
    }

    #[pyo3(signature = (bus_id, host, port, data, is_broadcast = false, track_probe = false))]
    pub fn miio_send_raw(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] bus_id: u64,
        host: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] port: u16,
        data: BytesLike,
        is_broadcast: bool,
        track_probe: bool,
    ) -> PyResult<()> {
        let ip: IpAddr = host
            .trim()
            .trim_start_matches('[')
            .trim_end_matches(']')
            .parse()
            .map_err(|e| PyValueError::new_err(format!("invalid MiIO target IP {host:?}: {e}")))?;
        let addr = SocketAddr::new(ip, port);
        let buf = data.into_vec();
        py.allow_threads(|| {
            self.inner
                .miio_send_raw(bus_id, addr, buf, is_broadcast, track_probe)
        })
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    #[pyo3(signature = (bus_id, did, plain_json, override_hdr_did = None, override_stamp = None))]
    pub fn miio_send_rpc(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] bus_id: u64,
        did: String,
        plain_json: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")]
        override_hdr_did: Option<u64>,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u32>")]
        override_stamp: Option<u32>,
    ) -> PyResult<()> {
        let buf = plain_json.into_vec();
        py.allow_threads(|| {
            self.inner
                .miio_send_rpc(bus_id, did, buf, override_hdr_did, override_stamp)
        })
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn miio_invalidate_prop(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] bus_id: u64,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] siid: i32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] piid: i32,
    ) {
        py.allow_threads(|| self.inner.miio_invalidate_prop(bus_id, did, siid, piid));
    }

    pub fn miio_clear_prop_diff(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] bus_id: u64,
    ) {
        py.allow_threads(|| self.inner.miio_clear_prop_diff(bus_id));
    }

    pub fn miio_peer_rtt_ms(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] bus_id: u64,
        did: &str,
    ) -> Option<f64> {
        py.allow_threads(|| self.inner.miio_peer_rtt_ms(bus_id, did))
    }

    pub fn metrics<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let m = py.allow_threads(|| self.inner.metrics());
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "esphome_conns", m.esphome_conns);
        dict_set!(py, d, "hci_taps", m.hci_taps);
        dict_set!(py, d, "mqtt_conns", m.mqtt_conns);
        dict_set!(py, d, "tcp_conns", m.tcp_conns);
        dict_set!(py, d, "udp_conns", m.udp_conns);
        dict_set!(py, d, "ws_conns", m.ws_conns);
        dict_set!(py, d, "link_conns", m.link_conns);
        dict_set!(py, d, "miio_buses", m.miio_buses);
        dict_set!(py, d, "ble_rx_total", m.ble_rx_total);
        dict_set!(py, d, "ble_dropped_filter", m.ble_dropped_filter);
        dict_set!(py, d, "ble_dropped_dedup", m.ble_dropped_dedup);
        dict_set!(py, d, "ble_emitted", m.ble_emitted);
        dict_set!(py, d, "state_dropped_dedup", m.state_dropped_dedup);
        dict_set!(py, d, "pings_replied", m.pings_replied);
        dict_set!(py, d, "events_queued", m.events_queued);
        dict_set!(py, d, "events_dropped_overflow", m.events_dropped_overflow);
        Ok(d)
    }

    pub fn shutdown(&self, py: Python<'_>) {
        py.allow_threads(|| {
            self.inner.shutdown();
            if let Some(ref rt) = self.owns_runtime {
                rt.shutdown();
            }
        });
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PySmartCoreIoHub>()?;
    Ok(())
}
