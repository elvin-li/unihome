use crate::py_util::{
    dict_get_int_opt, dict_get_opt, dict_set, py_any_to_serde_val, py_dict_to_serde_map,
    serde_map_to_py_dict,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use serde_json::{Map, Value};
use smartcore_omni::{
    current_epoch_ms, encode_mdns_announcement, BatchStaggerQueue as InnerStagger,
    DeviceStateSnapshot, GatewayLane, LanDiscoveryConfig, LanDiscoveryEngine as InnerDiscovery,
    MdnsAdvertiser as InnerMdns, MdnsServiceRecord, OmniCommand, OmniSwitchboard as InnerSwitchboard,
    OriginTag, SmartCoreRuntime,
};

fn snapshot_from_py(obj: &Bound<'_, PyAny>) -> PyResult<DeviceStateSnapshot> {
    let d = obj
        .downcast::<PyDict>()
        .map_err(|_| PyValueError::new_err("snapshot must be a dict"))?;
    let entity_id: String = dict_get_opt!(d.py(), d, "entity_id")
        .ok_or_else(|| PyValueError::new_err("snapshot missing 'entity_id'"))?;
    let did: String = dict_get_opt!(d.py(), d, "did").unwrap_or_default();
    let name: String = dict_get_opt!(d.py(), d, "name").unwrap_or_default();
    let room: String = dict_get_opt!(d.py(), d, "room").unwrap_or_default();
    let domain: String = dict_get_opt!(d.py(), d, "domain").unwrap_or_default();
    let aliases: Vec<String> = dict_get_opt!(d.py(), d, "aliases").unwrap_or_default();
    let state: String = dict_get_opt!(d.py(), d, "state").unwrap_or_default();
    let attributes: Map<String, Value> = match d.get_item(pyo3::intern!(d.py(), "attributes"))? {
        Some(v) if !v.is_none() => {
            if let Ok(ad) = v.downcast::<PyDict>() {
                py_dict_to_serde_map(ad, 0)?
            } else {
                match py_any_to_serde_val(&v, 0)? {
                    Value::Object(m) => m,
                    _ => return Err(PyValueError::new_err("snapshot 'attributes' must be a dict")),
                }
            }
        }
        _ => Map::new(),
    };
    let ranges: Value = match d.get_item(pyo3::intern!(d.py(), "ranges"))? {
        Some(v) if !v.is_none() => py_any_to_serde_val(&v, 0)?,
        _ => Value::Null,
    };
    let fast_path: bool = dict_get_opt!(d.py(), d, "fast_path").unwrap_or(false);
    let updated_at_ms: u64 = dict_get_int_opt!(d.py(), d, "updated_at_ms").unwrap_or(0);
    let revision: u64 = dict_get_int_opt!(d.py(), d, "revision").unwrap_or(0);
    Ok(DeviceStateSnapshot {
        entity_id,
        did,
        name,
        room,
        domain,
        aliases,
        state,
        attributes,
        ranges,
        fast_path,
        updated_at_ms,
        revision,
    })
}

#[pyclass]
#[derive(Clone)]
pub struct OmniSwitchboard {
    pub(crate) inner: InnerSwitchboard,
    pub(crate) runtime: SmartCoreRuntime,
}

#[pymethods]
impl OmniSwitchboard {
    #[new]
    #[pyo3(signature = (echo_ttl_ms=1500))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] echo_ttl_ms: u64,
    ) -> Self {
        Self {
            inner: InnerSwitchboard::new(echo_ttl_ms),
            runtime: SmartCoreRuntime::new(),
        }
    }

    pub fn is_runtime_running(&self) -> bool {
        self.runtime.is_running()
    }

    pub fn shutdown(&self, py: Python<'_>) {
        py.allow_threads(|| self.runtime.shutdown());
    }

    pub fn wakeup_fd(&self) -> Option<i32> {
        #[cfg(unix)]
        {
            self.inner.wakeup_fd()
        }
        #[cfg(not(unix))]
        {
            None
        }
    }

    pub fn drain_wakeup(&self) {
        self.inner.drain_wakeup();
    }

    #[pyo3(signature = (snapshot_json, origin="ha"))]
    pub fn update_state_json(
        &self,
        py: Python<'_>,
        snapshot_json: &str,
        origin: &str,
    ) -> PyResult<Vec<String>> {
        let tag = OriginTag::parse(origin);
        let notified = py
            .allow_threads(|| -> Result<Vec<OriginTag>, String> {
                let snap: DeviceStateSnapshot = serde_json::from_str(snapshot_json)
                    .map_err(|e| format!("invalid snapshot_json: {e}"))?;
                Ok(self.inner.update_state(snap, tag))
            })
            .map_err(PyValueError::new_err)?;
        Ok(notified.into_iter().map(|t| t.as_str().to_string()).collect())
    }

    #[pyo3(signature = (snapshot, origin="ha"))]
    pub fn update_state_py(
        &self,
        py: Python<'_>,
        snapshot: &Bound<'_, PyAny>,
        origin: &str,
    ) -> PyResult<Vec<String>> {
        let snap = snapshot_from_py(snapshot)?;
        let tag = OriginTag::parse(origin);
        let notified = py.allow_threads(|| self.inner.update_state(snap, tag));
        Ok(notified.into_iter().map(|t| t.as_str().to_string()).collect())
    }

    #[pyo3(signature = (snapshots, origin="ha"))]
    pub fn update_states_batch_py(
        &self,
        py: Python<'_>,
        snapshots: &Bound<'_, PyAny>,
        origin: &str,
    ) -> PyResult<Vec<Vec<String>>> {
        let iter = snapshots.iter()?;
        let mut snaps = Vec::with_capacity(snapshots.len().unwrap_or(0));
        for item in iter {
            snaps.push(snapshot_from_py(&item?)?);
        }
        let tag = OriginTag::parse(origin);
        let all_notified = py.allow_threads(|| {
            snaps
                .into_iter()
                .map(|snap| self.inner.update_state(snap, tag))
                .collect::<Vec<_>>()
        });
        Ok(all_notified
            .into_iter()
            .map(|ns| ns.into_iter().map(|t| t.as_str().to_string()).collect())
            .collect())
    }

    pub fn remove_device(&self, py: Python<'_>, entity_id: &str) {
        py.allow_threads(|| self.inner.remove_device(entity_id));
    }

    #[pyo3(signature = (entity_id, did="", generation=0))]
    pub fn is_command_valid(
        &self,
        py: Python<'_>,
        entity_id: &str,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] generation: u64,
    ) -> bool {
        py.allow_threads(|| self.inner.is_command_valid(entity_id, did, generation))
    }

    pub fn device_generation(&self, py: Python<'_>, entity_id: &str) -> u64 {
        py.allow_threads(|| self.inner.device_generation(entity_id))
    }

    #[pyo3(signature = (command_id, outcome, reason=""))]
    pub fn report_command_outcome(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] command_id: u64,
        outcome: &str,
        reason: &str,
    ) -> Vec<String> {
        let notified = py.allow_threads(|| self.inner.report_command_outcome(command_id, outcome, reason));
        notified.into_iter().map(|t| t.as_str().to_string()).collect()
    }

    pub fn enable_ecosystem_queue(&self, py: Python<'_>, target: &str, enabled: bool) {
        let tag = OriginTag::parse(target);
        py.allow_threads(|| self.inner.enable_ecosystem_queue(tag, enabled));
    }

    pub fn get_device_json(&self, py: Python<'_>, entity_id: &str) -> PyResult<Option<String>> {
        let snap = py.allow_threads(|| self.inner.get_device(entity_id));
        match snap {
            Some(s) => serde_json::to_string(&s)
                .map(Some)
                .map_err(|e| PyValueError::new_err(e.to_string())),
            None => Ok(None),
        }
    }

    pub fn snapshot_devices_json(&self, py: Python<'_>) -> PyResult<String> {
        let res = py.allow_threads(|| {
            let devs = self.inner.snapshot_devices();
            serde_json::to_string(&devs)
        });
        res.map_err(|e| PyValueError::new_err(e.to_string()))
    }

    pub fn dispatch_command_json(&self, py: Python<'_>, cmd_json: &str) -> PyResult<String> {
        py.allow_threads(|| -> Result<String, String> {
            let cmd: OmniCommand =
                serde_json::from_str(cmd_json).map_err(|e| format!("invalid cmd_json: {e}"))?;
            let res = self.inner.dispatch_command(cmd);
            serde_json::to_string(&res).map_err(|e| e.to_string())
        })
        .map_err(PyValueError::new_err)
    }

    #[pyo3(signature = (max_items=256))]
    pub fn drain_driver_commands_json(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_items: usize,
    ) -> PyResult<String> {
        let res = py.allow_threads(|| {
            let cmds = self.inner.drain_driver_commands(max_items);
            serde_json::to_string(&cmds)
        });
        res.map_err(|e| PyValueError::new_err(e.to_string()))
    }

    #[pyo3(signature = (max_items=256))]
    pub fn drain_driver_commands_py<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_items: usize,
    ) -> PyResult<Bound<'py, PyList>> {
        let cmds = py.allow_threads(|| self.inner.drain_driver_commands(max_items));
        let out = PyList::empty_bound(py);
        for cmd in cmds {
            let d = PyDict::new_bound(py);
            dict_set!(py, d, "id", cmd.id);
            dict_set!(py, d, "entity_id", cmd.entity_id);
            dict_set!(py, d, "did", cmd.did);
            dict_set!(py, d, "domain", cmd.domain);
            dict_set!(py, d, "service", cmd.service);
            dict_set!(py, d, "params", serde_map_to_py_dict(py, &cmd.params)?);
            dict_set!(py, d, "origin", cmd.origin.as_str());
            dict_set!(py, d, "context_id", cmd.context_id);
            dict_set!(py, d, "fast_path", cmd.fast_path);
            dict_set!(py, d, "ts_ms", cmd.ts_ms);
            dict_set!(py, d, "generation", cmd.generation);
            out.append(d)?;
        }
        Ok(out)
    }

    #[pyo3(signature = (target, max_items=256))]
    pub fn drain_ecosystem_deltas_json(
        &self,
        py: Python<'_>,
        target: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_items: usize,
    ) -> PyResult<String> {
        let tag = OriginTag::parse(target);
        let res = py.allow_threads(|| {
            let deltas = self.inner.drain_ecosystem_deltas(tag, max_items);
            serde_json::to_string(&deltas)
        });
        res.map_err(|e| PyValueError::new_err(e.to_string()))
    }

    pub fn metrics<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let (m, running) = py.allow_threads(|| (self.inner.metrics(), self.runtime.is_running()));
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "total_devices", m.total_devices);
        dict_set!(py, d, "fast_path_devices", m.fast_path_devices);
        dict_set!(py, d, "total_commands", m.total_commands);
        dict_set!(py, d, "fast_path_commands", m.fast_path_commands);
        dict_set!(py, d, "ha_fallback_commands", m.ha_fallback_commands);
        dict_set!(py, d, "echo_suppressed", m.echo_suppressed);
        dict_set!(py, d, "state_updates", m.state_updates);
        dict_set!(py, d, "hap_fanout", m.hap_fanout);
        dict_set!(py, d, "matter_fanout", m.matter_fanout);
        dict_set!(py, d, "gemini_fanout", m.gemini_fanout);
        dict_set!(py, d, "ha_fanout", m.ha_fanout);
        dict_set!(py, d, "pending_driver_commands", m.pending_driver_commands);
        dict_set!(py, d, "graph_revision", m.graph_revision);
        dict_set!(py, d, "pending_confirmations", m.pending_confirmations);
        dict_set!(py, d, "commands_rejected_full", m.commands_rejected_full);
        dict_set!(py, d, "commands_coalesced", m.commands_coalesced);
        dict_set!(py, d, "stale_state_dropped", m.stale_state_dropped);
        dict_set!(py, d, "stale_commands_dropped", m.stale_commands_dropped);
        dict_set!(py, d, "command_timeouts", m.command_timeouts);
        dict_set!(py, d, "command_failures", m.command_failures);
        dict_set!(py, d, "oldest_command_wait_ms", m.oldest_command_wait_ms);
        dict_set!(py, d, "poll_queue_overflows", m.poll_queue_overflows);
        dict_set!(py, d, "broadcast_receivers", m.broadcast_receivers);
        dict_set!(py, d, "runtime_running", running);
        Ok(d)
    }
}

#[pyclass]
pub struct BatchStaggerQueue {
    inner: InnerStagger,
}

#[pymethods]
impl BatchStaggerQueue {
    #[new]
    pub fn new() -> Self {
        Self {
            inner: InnerStagger::new(),
        }
    }

    #[pyo3(signature = (target_id, attr, value_json, lane="lan", gateway_key="default", now_ms=None))]
    pub fn enqueue(
        &self,
        py: Python<'_>,
        target_id: &str,
        attr: &str,
        value_json: &str,
        lane: &str,
        gateway_key: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] now_ms: Option<u64>,
    ) -> PyResult<u64> {
        let ts = now_ms.unwrap_or_else(current_epoch_ms);
        let lane = GatewayLane::parse(lane);
        py.allow_threads(|| -> Result<u64, String> {
            let val: Value =
                serde_json::from_str(value_json).map_err(|e| format!("invalid value_json: {e}"))?;
            Ok(self.inner.enqueue(target_id, attr, val, lane, gateway_key, ts))
        })
        .map_err(PyValueError::new_err)
    }

    #[pyo3(signature = (now_ms=None, max_items=64))]
    pub fn pop_ready_json(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] now_ms: Option<u64>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_items: usize,
    ) -> PyResult<String> {
        let ts = now_ms.unwrap_or_else(current_epoch_ms);
        let res = py.allow_threads(|| {
            let items = self.inner.pop_ready(ts, max_items);
            serde_json::to_string(&items)
        });
        res.map_err(|e| PyValueError::new_err(e.to_string()))
    }

    /// Single-FFI-call zero-JSON-roundtrip batch enqueue + pop_ready for `(target_id, attr, val, lane, gw_key)`.
    #[pyo3(signature = (items, now_ms=None, max_items=None))]
    pub fn coalesce_batch_py<'py>(
        &self,
        py: Python<'py>,
        items: &Bound<'py, PyAny>,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] now_ms: Option<u64>,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<usize>")] max_items: Option<usize>,
    ) -> PyResult<Bound<'py, PyList>> {
        let ts = now_ms.unwrap_or_else(current_epoch_ms);
        let mut parsed_batch: Vec<(String, String, Value, GatewayLane, String)> = Vec::new();
        for elem in items.iter()? {
            let tup = elem?;
            let target_id: String = tup.get_item(0)?.extract()?;
            let attr: String = tup.get_item(1)?.extract()?;
            let val = crate::py_util::py_any_to_serde_val(&tup.get_item(2)?, 0)?;
            let lane_s: String = tup.get_item(3)?.extract()?;
            let gw_key: String = tup.get_item(4)?.extract()?;
            parsed_batch.push((target_id, attr, val, GatewayLane::parse(&lane_s), gw_key));
        }
        let cap = max_items.unwrap_or_else(|| parsed_batch.len().saturating_add(16));
        let ready = py.allow_threads(|| {
            for (tid, attr, val, lane, gw) in parsed_batch {
                self.inner.enqueue(&tid, &attr, val, lane, &gw, ts);
            }
            self.inner.pop_ready(ts, cap)
        });
        let out = PyList::empty_bound(py);
        for it in ready {
            let d = PyDict::new_bound(py);
            dict_set!(py, d, "target_id", it.target_id.as_str());
            dict_set!(py, d, "attr", it.attr.as_str());
            let py_v = crate::py_util::serde_val_to_py(py, &it.value)?;
            d.set_item(pyo3::intern!(py, "value"), py_v)?;
            let lane_str = match it.lane {
                GatewayLane::BleMesh => "ble_mesh",
                GatewayLane::Rs485 => "rs485",
                GatewayLane::Lan => "lan",
            };
            dict_set!(py, d, "lane", lane_str);
            dict_set!(py, d, "gateway_key", it.gateway_key.as_str());
            dict_set!(py, d, "ready_at_ms", it.ready_at_ms);
            out.append(d)?;
        }
        Ok(out)
    }

    pub fn peek_next_ready_ms(&self, py: Python<'_>) -> Option<u64> {
        py.allow_threads(|| self.inner.peek_next_ready_ms())
    }

    pub fn remove_target(&self, py: Python<'_>, target_id: &str) -> usize {
        py.allow_threads(|| self.inner.remove_target(target_id))
    }

    pub fn stats<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let (pending, coalesced, rerouted, dropped) = py.allow_threads(|| self.inner.stats());
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "pending", pending);
        dict_set!(py, d, "coalesced", coalesced);
        dict_set!(py, d, "rerouted", rerouted);
        dict_set!(py, d, "dropped", dropped);
        Ok(d)
    }

    pub fn __len__(&self, py: Python<'_>) -> usize {
        py.allow_threads(|| self.inner.len())
    }
}

#[pyclass]
pub struct LanDiscoveryEngine {
    inner: InnerDiscovery,
}

#[pymethods]
impl LanDiscoveryEngine {
    #[new]
    pub fn new(switchboard: &OmniSwitchboard) -> Self {
        Self {
            inner: InnerDiscovery::new(switchboard.runtime.clone()),
        }
    }

    #[pyo3(signature = (config_json="{}"))]
    pub fn scan_json(&self, py: Python<'_>, config_json: &str) -> PyResult<String> {
        py.allow_threads(|| -> Result<String, String> {
            let cfg: LanDiscoveryConfig = if config_json.trim() == "{}" || config_json.trim().is_empty() {
                LanDiscoveryConfig::default()
            } else {
                serde_json::from_str(config_json)
                    .map_err(|e| format!("invalid discovery config: {e}"))?
            };
            let res = self.inner.scan(cfg).map_err(|e| e.to_string())?;
            serde_json::to_string(&res).map_err(|e| e.to_string())
        })
        .map_err(PyValueError::new_err)
    }
}

#[pyclass]
pub struct MdnsAdvertiser {
    inner: InnerMdns,
}

#[pymethods]
impl MdnsAdvertiser {
    #[new]
    pub fn new(switchboard: &OmniSwitchboard) -> Self {
        Self {
            inner: InnerMdns::new(switchboard.runtime.clone()),
        }
    }

    pub fn set_records_json(&self, py: Python<'_>, records_json: &str) -> PyResult<()> {
        py.allow_threads(|| -> Result<(), String> {
            let recs: Vec<MdnsServiceRecord> = serde_json::from_str(records_json)
                .map_err(|e| format!("invalid mDNS records JSON: {e}"))?;
            self.inner.set_records(recs);
            Ok(())
        })
        .map_err(PyValueError::new_err)
    }

    #[pyo3(signature = (port=5353))]
    pub fn start(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] port: u16,
    ) -> PyResult<()> {
        py.allow_threads(|| self.inner.start(port))
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    pub fn stop(&self, py: Python<'_>) {
        py.allow_threads(|| self.inner.stop());
    }
}

#[pyfunction]
pub fn mdns_encode_announcement_py(py: Python<'_>, record_json: &str) -> PyResult<Vec<u8>> {
    py.allow_threads(|| -> Result<Vec<u8>, String> {
        let rec: MdnsServiceRecord =
            serde_json::from_str(record_json).map_err(|e| format!("invalid mDNS record: {e}"))?;
        Ok(encode_mdns_announcement(&rec))
    })
    .map_err(PyValueError::new_err)
}


#[pyfunction]
#[pyo3(signature = (members, all_mode = false))]
#[allow(clippy::type_complexity)]
pub fn aggregate_light_group_py(
    members: Vec<(
        bool,
        String,
        Option<i64>,
        Option<i64>,
        Option<(i64, i64, i64)>,
        String,
        String,
    )>,
    all_mode: bool,
) -> (
    bool,
    Option<bool>,
    Option<u16>,
    Option<u32>,
    Option<(u8, u8, u8)>,
    bool,
    Option<String>,
) {
    let snaps: Vec<smartcore_omni::LightMemberSnapshot<'_>> = members
        .iter()
        .map(
            |(is_light, st, br, ct, rgb, cm, fx)| smartcore_omni::LightMemberSnapshot {
                is_light_domain: *is_light,
                state: st.as_str(),
                brightness: *br,
                color_temp_kelvin: *ct,
                rgb_color: *rgb,
                color_mode: cm.as_str(),
                effect: fx.as_str(),
            },
        )
        .collect();
    let agg = smartcore_omni::aggregate_light_group(&snaps, all_mode);
    (
        agg.available,
        agg.is_on,
        agg.brightness,
        agg.color_temp_kelvin,
        agg.rgb_color,
        agg.has_active_color_mode,
        agg.effect,
    )
}

#[pyclass(name = "NativePollScheduler")]
pub struct PyNativePollScheduler {
    inner: smartcore_omni::PollSchedulerCore,
}

#[pymethods]
impl PyNativePollScheduler {
    #[new]
    #[pyo3(signature = (max_dids = 16384))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_dids: usize,
    ) -> Self {
        Self {
            inner: smartcore_omni::PollSchedulerCore::new(max_dids),
        }
    }

    #[pyo3(signature = (did, due_ms, prio = 1))]
    pub fn schedule(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] due_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] prio: u8,
    ) -> bool {
        self.inner.schedule(did, due_ms, prio)
    }

    #[pyo3(signature = (did, due_ms, prio = 1))]
    pub fn reschedule_exact(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] due_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] prio: u8,
    ) -> bool {
        self.inner.reschedule_exact(did, due_ms, prio)
    }

    #[pyo3(signature = (dids, base_due_ms, step_ms = 50, prio = 1))]
    pub fn schedule_staggered(
        &self,
        dids: Vec<String>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] base_due_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] step_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] prio: u8,
    ) -> usize {
        self.inner.schedule_staggered(dids, base_due_ms, step_ms, prio)
    }

    #[pyo3(signature = (did, now_ms, base_ms = 5000, max_ms = 300000, prio = 2))]
    pub fn record_failure_backoff(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] base_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] max_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] prio: u8,
    ) -> u64 {
        self.inner.record_failure_backoff(did, now_ms, base_ms, max_ms, prio)
    }

    pub fn record_success(&self, did: &str) {
        self.inner.record_success(did);
    }

    pub fn forget(&self, did: &str) -> bool {
        self.inner.forget(did)
    }

    pub fn contains(&self, did: &str) -> bool {
        self.inner.contains(did)
    }

    pub fn get_entry(&self, did: &str) -> Option<(u64, u8, u32)> {
        self.inner.get_entry(did)
    }

    pub fn next_due_ms(&self) -> Option<u64> {
        self.inner.next_due_ms()
    }

    #[pyo3(signature = (now_ms, max_items = 64))]
    pub fn pop_due(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_items: usize,
    ) -> Vec<(String, u8)> {
        py.allow_threads(|| self.inner.pop_due(now_ms, max_items))
    }

    pub fn clear(&self) {
        self.inner.clear();
    }

    pub fn __len__(&self) -> usize {
        self.inner.len()
    }
}

#[pyfunction]
#[pyo3(signature = (members, has_transition = false, brightness = None, color_temp_kelvin = None, rgb_color = None, has_effect = false))]
pub fn bucket_light_group_turn_on_py(
    members: Vec<(String, bool, bool, bool, bool, u32, u32, bool)>,
    has_transition: bool,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u16>")] brightness: Option<u16>,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u32>")] color_temp_kelvin: Option<u32>,
    rgb_color: Option<(u8, u8, u8)>,
    has_effect: bool,
) -> Vec<(Vec<String>, bool, Option<u16>, Option<u32>, Option<(u8, u8, u8)>, bool)> {
    let specs: Vec<smartcore_omni::LightMemberCapSpec<'_>> = members
        .iter()
        .map(
            |(
                eid,
                sup_trans,
                sup_bright,
                sup_ct,
                sup_rgb,
                min_k,
                max_k,
                sup_fx,
            )| smartcore_omni::LightMemberCapSpec {
                entity_id: eid.as_str(),
                supports_transition: *sup_trans,
                supports_brightness: *sup_bright,
                supports_color_temp: *sup_ct,
                supports_rgb: *sup_rgb,
                min_kelvin: *min_k,
                max_kelvin: *max_k,
                supports_requested_effect: *sup_fx,
            },
        )
        .collect();
    let req = smartcore_omni::LightTurnOnRequest {
        transition_ms: if has_transition { Some(1) } else { None },
        brightness,
        color_temp_kelvin,
        rgb_color,
        effect: if has_effect { Some("_") } else { None },
    };
    smartcore_omni::bucket_light_group_turn_on(&specs, &req)
        .into_iter()
        .map(|b| (
            b.entity_ids,
            b.use_transition,
            b.brightness,
            b.color_temp_kelvin,
            b.rgb_color,
            b.use_effect,
        ))
        .collect()
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<OmniSwitchboard>()?;
    m.add_class::<BatchStaggerQueue>()?;
    m.add_class::<PyNativePollScheduler>()?;
    m.add_class::<LanDiscoveryEngine>()?;
    m.add_class::<MdnsAdvertiser>()?;
    m.add_function(wrap_pyfunction!(mdns_encode_announcement_py, m)?)?;
    m.add_function(wrap_pyfunction!(aggregate_light_group_py, m)?)?;
    m.add_function(wrap_pyfunction!(bucket_light_group_turn_on_py, m)?)?;
    Ok(())
}
