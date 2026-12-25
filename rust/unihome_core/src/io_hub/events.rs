use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyList, PyTuple};
use smartcore_omni::IoEvent;

use crate::ble::{adv_is_empty, parsed_hci_adv_to_py};

pub(super) fn events_to_py_list<'py>(py: Python<'py>, events: Vec<IoEvent>) -> PyResult<Bound<'py, PyList>> {
        let mut out_items: Vec<PyObject> = Vec::with_capacity(events.len());
        for ev in events {
            match ev {
                IoEvent::Connected(cid) => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "connected").clone().into_py(py),
                            cid.into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::Frame {
                    conn_id,
                    msg_type,
                    payload,
                } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "frame").clone().into_py(py),
                            conn_id.into_py(py),
                            msg_type.into_py(py),
                            PyBytes::new_bound(py, &payload).into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::BleAdv {
                    conn_id,
                    mac,
                    rssi,
                    addr_type,
                    raw_ad,
                } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "ble_adv").clone().into_py(py),
                            conn_id.into_py(py),
                            mac.into_py(py),
                            rssi.into_py(py),
                            addr_type.into_py(py),
                            PyBytes::new_bound(py, &raw_ad).into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::HciAdv { tap_id, adv } => {
                    if adv.rssi == 127 || adv_is_empty(&adv) {
                        continue;
                    }
                    let adv_py = parsed_hci_adv_to_py(py, &adv)?;
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "hci_adv").clone().into_py(py),
                            tap_id.into_py(py),
                            adv_py.into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::HciHeartbeat { tap_id } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[::pyo3::intern!(py, "hci_hb").clone().into_py(py), tap_id.into_py(py)],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::Disconnected { conn_id, reason } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "disconnected").clone().into_py(py),
                            conn_id.into_py(py),
                            reason.into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::TapClosed { tap_id, reason } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "tap_closed").clone().into_py(py),
                            tap_id.into_py(py),
                            reason.into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::MqttConnected {
                    conn_id,
                    peer_cert_der,
                } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "mqtt_connected").clone().into_py(py),
                            conn_id.into_py(py),
                            PyBytes::new_bound(py, &peer_cert_der).into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::MqttFrame {
                    conn_id,
                    packet_type,
                    flags,
                    topic,
                    packet_id,
                    payload,
                    raw_remaining,
                } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "mqtt_frame").clone().into_py(py),
                            conn_id.into_py(py),
                            packet_type.into_py(py),
                            flags.into_py(py),
                            topic.into_py(py),
                            packet_id.into_py(py),
                            PyBytes::new_bound(py, &payload).into_py(py),
                            PyBytes::new_bound(py, &raw_remaining).into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::MqttPingRtt { conn_id, rtt_ms } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "mqtt_ping_rtt").clone().into_py(py),
                            conn_id.into_py(py),
                            rtt_ms.into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::MqttClosed { conn_id, reason } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "mqtt_closed").clone().into_py(py),
                            conn_id.into_py(py),
                            reason.into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::TcpConnected { conn_id } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[::pyo3::intern!(py, "tcp_connected").clone().into_py(py), conn_id.into_py(py)],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::TcpData { conn_id, data } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "tcp_data").clone().into_py(py),
                            conn_id.into_py(py),
                            PyBytes::new_bound(py, &data).into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::TcpClosed { conn_id, reason } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "tcp_closed").clone().into_py(py),
                            conn_id.into_py(py),
                            reason.into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::UdpDatagram { sock_id, data } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "udp_datagram").clone().into_py(py),
                            sock_id.into_py(py),
                            PyBytes::new_bound(py, &data).into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::UdpClosed { sock_id, reason } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "udp_closed").clone().into_py(py),
                            sock_id.into_py(py),
                            reason.into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::WsConnected { conn_id } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[::pyo3::intern!(py, "ws_connected").clone().into_py(py), conn_id.into_py(py)],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::WsMessage {
                    conn_id,
                    is_binary,
                    data,
                } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "ws_msg").clone().into_py(py),
                            conn_id.into_py(py),
                            is_binary.into_py(py),
                            PyBytes::new_bound(py, &data).into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::WsPong { conn_id, rtt_ms } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "ws_pong").clone().into_py(py),
                            conn_id.into_py(py),
                            rtt_ms.into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::WsClosed { conn_id, reason } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "ws_closed").clone().into_py(py),
                            conn_id.into_py(py),
                            reason.into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::LinkConnected {
                    conn_id,
                    server_name,
                    authenticated,
                    frame_auth,
                } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "link_connected").clone().into_py(py),
                            conn_id.into_py(py),
                            server_name.into_py(py),
                            authenticated.into_py(py),
                            frame_auth.into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::LinkFrame {
                    conn_id,
                    ftype,
                    seq,
                    inner,
                } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "link_frame").clone().into_py(py),
                            conn_id.into_py(py),
                            ftype.into_py(py),
                            seq.into_py(py),
                            PyBytes::new_bound(py, &inner).into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::LinkPingRtt { conn_id, rtt_ms } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "link_ping_rtt").clone().into_py(py),
                            conn_id.into_py(py),
                            rtt_ms.into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::LinkClosed { conn_id, reason } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "link_closed").clone().into_py(py),
                            conn_id.into_py(py),
                            reason.into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::MiioHello {
                    bus_id,
                    peer_addr,
                    did,
                    stamp,
                    token_present,
                    rtt_ms,
                    raw_header,
                } => {
                    let addr_tup = (peer_addr.ip().to_string(), peer_addr.port());
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "miio_hello").clone().into_py(py),
                            bus_id.into_py(py),
                            addr_tup.into_py(py),
                            did.into_py(py),
                            stamp.into_py(py),
                            token_present.into_py(py),
                            rtt_ms.into_py(py),
                            PyBytes::new_bound(py, &raw_header).into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::MiioMessage {
                    bus_id,
                    did,
                    peer_addr,
                    hdr_did,
                    stamp,
                    acked_uplink,
                    plain_json,
                } => {
                    let addr_tup = (peer_addr.ip().to_string(), peer_addr.port());
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "miio_msg").clone().into_py(py),
                            bus_id.into_py(py),
                            did.into_py(py),
                            addr_tup.into_py(py),
                            hdr_did.into_py(py),
                            stamp.into_py(py),
                            acked_uplink.into_py(py),
                            PyBytes::new_bound(py, &plain_json).into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::MiioRawDatagram {
                    bus_id,
                    peer_addr,
                    data,
                } => {
                    let addr_tup = (peer_addr.ip().to_string(), peer_addr.port());
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "miio_raw").clone().into_py(py),
                            bus_id.into_py(py),
                            addr_tup.into_py(py),
                            PyBytes::new_bound(py, &data).into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
                IoEvent::MiioClosed { bus_id, reason } => {
                    let tup = PyTuple::new_bound(
                        py,
                        &[
                            ::pyo3::intern!(py, "miio_closed").clone().into_py(py),
                            bus_id.into_py(py),
                            reason.into_py(py),
                        ],
                    );
                    out_items.push(tup.into_py(py));
                }
            }
        }
        Ok(PyList::new_bound(py, out_items))
}
