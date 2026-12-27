//! Zero-intermediate-dict PyO3 bridge for `OmniStateEngine`, `CompiledEntityFilter`, and Curator DSU.
//!
//! Directly reads Home Assistant `Event` and `State` objects from CPython pointers, sanitizes
//! `attributes` (`dict` / `ReadOnlyDict` / `Mapping`) into Rust `serde_json::Map<String, Value>`
//! without allocating intermediate Python dictionaries, diffs against Rust-resident state hashes,
//! and pushes straight into `OmniSwitchboard` with GIL released.
#![allow(unused_imports)]

use crate::omni::OmniSwitchboard;
use crate::py_util::{dict_get_int_opt, dict_get_opt, dict_set, py_any_to_serde_val, serde_map_to_py_dict};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{
    PyBool, PyDict, PyFloat, PyInt, PyList, PyMapping, PySequence, PySet, PyString, PyTuple,
};
use rustc_hash::FxHashSet;
use serde_json::{Map, Number, Value};
use smartcore_omni::{
    current_epoch_ms, curator_assign_clusters, CompiledEntityFilter as InnerFilter,
    CuratorClusterInput, DeviceStateSnapshot, EntityFilterSpec, EntityMetaRecord, FastPathAction,
    FastPathPropFmt, FastPathSpec, OmniStateEngine as InnerStateEngine, OriginTag,
    INGEST_ADMITTED_HAP, INGEST_ADMITTED_MATTER, INGEST_NEED_META, INGEST_NOOP, INGEST_PUSHED,
    INGEST_REMOVED,
};
use std::time::Instant;

#[pyclass(name = "CompiledEntityFilter")]
#[derive(Clone)]
pub struct PyCompiledEntityFilter {
    pub(crate) inner: InnerFilter,
}

#[pyclass(name = "OmniStateEngine")]
#[derive(Clone)]
pub struct PyOmniStateEngine {
    inner: InnerStateEngine,
}

fn monotonic_ms() -> u64 {
    static START: std::sync::OnceLock<Instant> = std::sync::OnceLock::new();
    START.get_or_init(Instant::now).elapsed().as_millis() as u64
}

#[inline]
fn py_scalar_to_safe_json(val: &Bound<'_, PyAny>) -> PyResult<Option<Value>> {
    if val.is_none() {
        return Ok(Some(Value::Null));
    }
    if val.is_instance_of::<PyBool>() {
        return Ok(Some(Value::Bool(val.extract::<bool>()?)));
    }
    if val.is_instance_of::<PyInt>() {
        if let Ok(iv) = val.extract::<i64>() {
            return Ok(Some(Value::Number(Number::from(iv))));
        }
        if let Ok(uv) = val.extract::<u64>() {
            return Ok(Some(Value::Number(Number::from(uv))));
        }
        return Ok(None);
    }
    if val.is_instance_of::<PyFloat>() {
        let fv = val.extract::<f64>()?;
        if !fv.is_finite() {
            return Ok(None);
        }
        return Ok(Number::from_f64(fv).map(Value::Number));
    }
    if let Ok(ps) = val.downcast::<PyString>() {
        if let Ok(s) = ps.to_str() {
            return Ok(Some(Value::String(s.to_owned())));
        }
        return Ok(Some(Value::String(ps.to_string_lossy().into_owned())));
    }
    Ok(None)
}

#[inline]
fn is_dropped_attr_key(k: &str) -> bool {
    matches!(k, "entity_picture" | "icon" | "access_token")
}

fn sanitize_kv_into(
    map: &mut Map<String, Value>,
    k_any: &Bound<'_, PyAny>,
    v_any: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let key_cow: String = if let Ok(ps) = k_any.downcast::<PyString>() {
        match ps.to_str() {
            Ok(s) => {
                if is_dropped_attr_key(s) {
                    return Ok(());
                }
                s.to_owned()
            }
            Err(_) => {
                let s = ps.to_string_lossy().into_owned();
                if is_dropped_attr_key(&s) {
                    return Ok(());
                }
                s
            }
        }
    } else {
        let s = k_any.str()?.to_string_lossy().into_owned();
        if is_dropped_attr_key(&s) {
            return Ok(());
        }
        s
    };

    if let Some(sv) = py_scalar_to_safe_json(v_any)? {
        map.insert(key_cow, sv);
        return Ok(());
    }
    if v_any.is_instance_of::<PyList>() || v_any.is_instance_of::<PyTuple>() {
        let seq = v_any.downcast::<PySequence>()?;
        let len = seq.len().unwrap_or(0);
        let mut arr = Vec::with_capacity(len.min(16));
        for idx in 0..len {
            let item = seq.get_item(idx)?;
            if let Some(sv) = py_scalar_to_safe_json(&item)? {
                arr.push(sv);
                if arr.len() >= 16 {
                    break;
                }
            }
        }
        map.insert(key_cow, Value::Array(arr));
    }
    Ok(())
}

/// Convert any Python mapping (`dict`, HA `ReadOnlyDict`, custom `Mapping`) directly into
/// sanitized Rust `Map<String, Value>` in a single pass with zero Python dict allocation.
pub fn py_mapping_to_sanitized_attrs(raw_opt: Option<&Bound<'_, PyAny>>) -> PyResult<Map<String, Value>> {
    let Some(raw) = raw_opt else {
        return Ok(Map::new());
    };
    if raw.is_none() {
        return Ok(Map::new());
    }
    if let Ok(dct) = raw.downcast::<PyDict>() {
        let mut out = Map::with_capacity(dct.len());
        for (k, v) in dct.iter() {
            sanitize_kv_into(&mut out, &k, &v)?;
        }
        return Ok(out);
    }
    if let Ok(mapping) = raw.downcast::<PyMapping>() {
        let items = mapping.items()?;
        let len = items.len().unwrap_or(0);
        let mut out = Map::with_capacity(len);
        for idx in 0..len {
            let pair = items.get_item(idx)?;
            let k = pair.get_item(0)?;
            let v = pair.get_item(1)?;
            sanitize_kv_into(&mut out, &k, &v)?;
        }
        return Ok(out);
    }
    // Fallback for custom mapping-like objects exposing `.items()`
    if let Ok(items_obj) = raw.call_method0(pyo3::intern!(raw.py(), "items")) {
        let mut out = Map::new();
        for pair in items_obj.iter()? {
            let pair = pair?;
            let k = pair.get_item(0)?;
            let v = pair.get_item(1)?;
            sanitize_kv_into(&mut out, &k, &v)?;
        }
        return Ok(out);
    }
    Ok(Map::new())
}

fn extract_str_list_from_dict(d: &Bound<'_, PyDict>, key: &Bound<'_, PyString>) -> PyResult<Vec<String>> {
    let Some(val) = d.get_item(key)? else {
        return Ok(Vec::new());
    };
    if val.is_none() || val.is_instance_of::<PyString>() || val.is_instance_of::<PyDict>() {
        return Ok(Vec::new());
    }
    let mut out = Vec::new();
    for item in val.iter()? {
        let item = item?;
        let s = item.str()?.to_string_lossy().trim().to_string();
        if !s.is_empty() {
            out.push(s);
        }
    }
    Ok(out)
}

fn filter_spec_from_py(flt_any: &Bound<'_, PyAny>) -> PyResult<EntityFilterSpec> {
    if flt_any.is_none() {
        return Ok(EntityFilterSpec::default());
    }
    let py = flt_any.py();
    let d: Bound<'_, PyDict> = if let Ok(dct) = flt_any.downcast::<PyDict>() {
        dct.clone()
    } else {
        let dct = PyDict::new_bound(py);
        if let Ok(items) = flt_any.call_method0(pyo3::intern!(py, "items")) {
            for pair in items.iter()? {
                let p = pair?;
                dct.set_item(p.get_item(0)?, p.get_item(1)?)?;
            }
        }
        dct
    };
    let mut inc_domains = extract_str_list_from_dict(&d, pyo3::intern!(py, "include_domains"))?;
    if inc_domains.is_empty() {
        inc_domains = extract_str_list_from_dict(&d, pyo3::intern!(py, "domains"))?;
    }
    Ok(EntityFilterSpec {
        include_entities: extract_str_list_from_dict(&d, pyo3::intern!(py, "include_entities"))?,
        include_domains: inc_domains,
        include_entity_globs: extract_str_list_from_dict(
            &d,
            pyo3::intern!(py, "include_entity_globs"),
        )?,
        exclude_entities: extract_str_list_from_dict(&d, pyo3::intern!(py, "exclude_entities"))?,
        exclude_domains: extract_str_list_from_dict(&d, pyo3::intern!(py, "exclude_domains"))?,
        exclude_entity_globs: extract_str_list_from_dict(
            &d,
            pyo3::intern!(py, "exclude_entity_globs"),
        )?,
        include_labels: extract_str_list_from_dict(&d, pyo3::intern!(py, "include_labels"))?,
        exclude_labels: extract_str_list_from_dict(&d, pyo3::intern!(py, "exclude_labels"))?,
        include_areas: extract_str_list_from_dict(&d, pyo3::intern!(py, "include_areas"))?,
        exclude_areas: extract_str_list_from_dict(&d, pyo3::intern!(py, "exclude_areas"))?,
        include_platforms: extract_str_list_from_dict(&d, pyo3::intern!(py, "include_platforms"))?,
        exclude_platforms: extract_str_list_from_dict(&d, pyo3::intern!(py, "exclude_platforms"))?,
    })
}

fn meta_from_py_dict(d: &Bound<'_, PyDict>) -> PyResult<EntityMetaRecord> {
    let py = d.py();
    Ok(EntityMetaRecord {
        did: dict_get_opt!(py, d, "did").unwrap_or_default(),
        name: dict_get_opt!(py, d, "name").unwrap_or_default(),
        room: dict_get_opt!(py, d, "room").unwrap_or_default(),
        area_id: dict_get_opt!(py, d, "area_id").unwrap_or_default(),
        area_name: dict_get_opt!(py, d, "area_name").unwrap_or_default(),
        domain: dict_get_opt!(py, d, "domain").unwrap_or_default(),
        aliases: extract_str_list_from_dict(d, pyo3::intern!(py, "aliases"))?,
        labels: extract_str_list_from_dict(d, pyo3::intern!(py, "labels"))?,
        platform: dict_get_opt!(py, d, "platform").unwrap_or_default(),
        filtered_out: dict_get_opt!(py, d, "filtered_out").unwrap_or(false),
        bridge_only: dict_get_opt!(py, d, "bridge_only").unwrap_or(false),
    })
}

fn meta_to_py_dict<'py>(py: Python<'py>, m: &EntityMetaRecord) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "did", &m.did);
    dict_set!(py, d, "name", &m.name);
    dict_set!(py, d, "room", &m.room);
    dict_set!(py, d, "area_id", &m.area_id);
    dict_set!(py, d, "area_name", &m.area_name);
    dict_set!(py, d, "domain", &m.domain);
    dict_set!(py, d, "aliases", PyList::new_bound(py, &m.aliases));
    dict_set!(py, d, "labels", PyList::new_bound(py, &m.labels));
    dict_set!(py, d, "platform", &m.platform);
    dict_set!(py, d, "filtered_out", m.filtered_out);
    dict_set!(py, d, "bridge_only", m.bridge_only);
    Ok(d)
}

#[pymethods]
impl PyCompiledEntityFilter {
    #[new]
    #[pyo3(signature = (flt=None))]
    pub fn new(flt: Option<&Bound<'_, PyAny>>) -> PyResult<Self> {
        let spec = match flt {
            Some(obj) => filter_spec_from_py(obj)?,
            None => EntityFilterSpec::default(),
        };
        Ok(Self {
            inner: InnerFilter::compile(&spec),
        })
    }

    pub fn is_passthrough(&self) -> bool {
        self.inner.is_passthrough()
    }

    pub fn explicit_included_minus_excluded(&self) -> Vec<String> {
        self.inner.explicit_included_minus_excluded()
    }

    #[pyo3(signature = (entity_id, domain="", area_id="", room="", labels=Vec::new(), platform=""))]
    pub fn matches_fields(
        &self,
        entity_id: &str,
        domain: &str,
        area_id: &str,
        room: &str,
        labels: Vec<String>,
        platform: &str,
    ) -> bool {
        self.inner
            .matches_entity(entity_id, domain, area_id, room, &labels, platform)
    }

    pub fn matches_snap(&self, snap: &Bound<'_, PyAny>) -> PyResult<bool> {
        let py = snap.py();
        let d = if let Ok(dct) = snap.downcast::<PyDict>() {
            dct.clone()
        } else {
            let dct = PyDict::new_bound(py);
            if let Ok(items) = snap.call_method0(pyo3::intern!(py, "items")) {
                for pair in items.iter()? {
                    let p = pair?;
                    dct.set_item(p.get_item(0)?, p.get_item(1)?)?;
                }
            }
            dct
        };
        let eid: String = dict_get_opt!(py, &d, "entity_id").unwrap_or_default();
        if eid.trim().is_empty() {
            return Ok(false);
        }
        if self.inner.is_passthrough() {
            return Ok(true);
        }
        let dom: String = dict_get_opt!(py, &d, "domain").unwrap_or_default();
        let aid: String = dict_get_opt!(py, &d, "area_id").unwrap_or_default();
        let room_opt: Option<String> = dict_get_opt!(py, &d, "room");
        let area_name_opt: Option<String> = dict_get_opt!(py, &d, "area_name");
        let room: String = room_opt
            .filter(|s| !s.is_empty())
            .or(area_name_opt)
            .unwrap_or_default();
        let labels = extract_str_list_from_dict(&d, pyo3::intern!(py, "labels"))?;
        let plat: String = dict_get_opt!(py, &d, "platform").unwrap_or_default();
        Ok(self
            .inner
            .matches_entity(&eid, &dom, &aid, &room, &labels, &plat))
    }

    /// Filter a Python list of snapshot dicts in C/Rust without copying matching dict objects.
    pub fn filter_snapshots<'py>(
        &self,
        py: Python<'py>,
        snaps: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyList>> {
        if self.inner.is_passthrough() {
            if let Ok(lst) = snaps.downcast::<PyList>() {
                return Ok(lst.clone());
            }
        }
        let out = PyList::empty_bound(py);
        for item in snaps.iter()? {
            let item = item?;
            if self.matches_snap(&item)? {
                out.append(item)?;
            }
        }
        Ok(out)
    }
}


#[pymethods]
impl PyOmniStateEngine {
    #[new]
    pub fn new(switchboard: &OmniSwitchboard) -> Self {
        Self {
            inner: InnerStateEngine::new(switchboard.inner.clone()),
        }
    }

    #[pyo3(signature = (raw=None))]
    pub fn sanitize_attrs<'py>(
        &self,
        py: Python<'py>,
        raw: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let map = py_mapping_to_sanitized_attrs(raw)?;
        serde_map_to_py_dict(py, &map)
    }

    /// Direct zero-dict CPython `Event` ingestion for Home Assistant `state_changed`.
    #[pyo3(signature = (event, now_mono_ms=None, now_epoch_ms=None))]
    pub fn ingest_ha_event(
        &self,
        py: Python<'_>,
        event: &Bound<'_, PyAny>,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] now_mono_ms: Option<u64>,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] now_epoch_ms: Option<u64>,
    ) -> PyResult<u32> {
        let mono_ms = now_mono_ms.unwrap_or_else(monotonic_ms);

        // 1. Check `event.context.id` against Rust `SelfContextTable` before touching `event.data`
        let mut ctx_id = String::new();
        if let Ok(ctx_obj) = event.getattr(pyo3::intern!(py, "context")) {
            if !ctx_obj.is_none() {
                if let Ok(cid_obj) = ctx_obj.getattr(pyo3::intern!(py, "id")) {
                    if !cid_obj.is_none() {
                        if let Ok(ps) = cid_obj.downcast::<PyString>() {
                            ctx_id = ps.to_string_lossy().into_owned();
                        } else if let Ok(s) = cid_obj.str() {
                            ctx_id = s.to_string_lossy().into_owned();
                        }
                    }
                }
            }
        }
        if !ctx_id.is_empty() && self.inner.check_self_context(&ctx_id, mono_ms) {
            // Fast echo drop via ingest_ha_state_change counter path
            return Ok(self
                .inner
                .ingest_ha_state_change(&ctx_id, mono_ms, 0, "", None));
        }

        // 2. Extract `event.data["entity_id"]` & `event.data["new_state"]`
        let Ok(data_obj) = event.getattr(pyo3::intern!(py, "data")) else {
            return Ok(INGEST_NOOP);
        };
        if data_obj.is_none() {
            return Ok(INGEST_NOOP);
        }
        let (eid_opt, new_st_opt): (Option<Bound<'_, PyAny>>, Option<Bound<'_, PyAny>>) =
            if let Ok(dct) = data_obj.downcast::<PyDict>() {
                (
                    dct.get_item(pyo3::intern!(py, "entity_id"))?,
                    dct.get_item(pyo3::intern!(py, "new_state"))?,
                )
            } else {
                (
                    data_obj.get_item(pyo3::intern!(py, "entity_id")).ok(),
                    data_obj.get_item(pyo3::intern!(py, "new_state")).ok(),
                )
            };

        let Some(eid_obj) = eid_opt.filter(|o| !o.is_none()) else {
            return Ok(INGEST_NOOP);
        };
        let eid = if let Ok(ps) = eid_obj.downcast::<PyString>() {
            ps.to_string_lossy().trim().to_string()
        } else {
            eid_obj.str()?.to_string_lossy().trim().to_string()
        };
        if eid.is_empty() {
            return Ok(INGEST_NOOP);
        }

        let Some(new_st) = new_st_opt.filter(|o| !o.is_none()) else {
            let flags = py.allow_threads(|| {
                self.inner
                    .ingest_ha_state_change("", mono_ms, 0, &eid, None)
            });
            return Ok(flags);
        };

        // Early O(1) single-lock check: if bounded & untracked & meta uncached, request meta; if filtered, skip!
        let meta = self.inner.get_entity_meta(&eid);
        if !self.inner.is_entity_tracked(&eid) && meta.is_none() {
            return Ok(INGEST_NEED_META);
        }
        if meta.as_ref().is_some_and(|m| m.filtered_out) {
            return Ok(INGEST_NOOP);
        }

        // 3. Extract `new_state.state` & sanitize `new_state.attributes` directly into Rust `Map`
        let state_str = match new_st.getattr(pyo3::intern!(py, "state")) {
            Ok(st_obj) if !st_obj.is_none() => {
                let s = if let Ok(ps) = st_obj.downcast::<PyString>() {
                    ps.to_string_lossy().into_owned()
                } else {
                    st_obj.str()?.to_string_lossy().into_owned()
                };
                if s.is_empty() {
                    "unknown".to_string()
                } else {
                    s
                }
            }
            _ => "unknown".to_string(),
        };
        let raw_attrs_opt = new_st.getattr(pyo3::intern!(py, "attributes")).ok();
        let sanitized_attrs = py_mapping_to_sanitized_attrs(raw_attrs_opt.as_ref())?;
        let epoch_ms = now_epoch_ms.unwrap_or_else(current_epoch_ms);

        let flags = py.allow_threads(|| {
            self.inner.ingest_ha_state_change(
                "",
                mono_ms,
                epoch_ms,
                &eid,
                Some((&state_str, sanitized_attrs)),
            )
        });
        Ok(flags)
    }

    /// Batch ingest driver updates `[(eid, fallback_name, state_str, raw_attrs_mapping), ...]`.
    #[pyo3(signature = (did, items, now_epoch_ms=None))]
    pub fn ingest_driver_states(
        &self,
        py: Python<'_>,
        did: &str,
        items: &Bound<'_, PyAny>,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] now_epoch_ms: Option<u64>,
    ) -> PyResult<u32> {
        let mut updates = Vec::new();
        for item in items.iter()? {
            let tup = item?.downcast::<PyTuple>()?.clone();
            if tup.len() < 4 {
                continue;
            }
            let eid: String = tup.get_item(0)?.extract()?;
            let fallback_name: String = tup.get_item(1)?.extract().unwrap_or_default();
            let st_raw: String = tup.get_item(2)?.extract().unwrap_or_default();
            let state_str = if st_raw.is_empty() {
                "unknown".to_string()
            } else {
                st_raw
            };
            let attrs_obj = tup.get_item(3)?;
            let clean_attrs = py_mapping_to_sanitized_attrs(Some(&attrs_obj))?;
            updates.push((eid, fallback_name, state_str, clean_attrs));
        }
        let epoch_ms = now_epoch_ms.unwrap_or_else(current_epoch_ms);
        Ok(py.allow_threads(|| self.inner.ingest_driver_updates(did, epoch_ms, updates)))
    }

    /// Bulk-sync initial entity snapshots + metadata into `OmniStateEngine` and `OmniSwitchboard`.
    #[pyo3(signature = (snapshots, metas, origin="ha"))]
    pub fn sync_full_snapshots_py(
        &self,
        py: Python<'_>,
        snapshots: &Bound<'_, PyAny>,
        metas: &Bound<'_, PyDict>,
        origin: &str,
    ) -> PyResult<()> {
        let tag = OriginTag::parse(origin);
        let mut batch = Vec::with_capacity(snapshots.len().unwrap_or(0));
        for item in snapshots.iter()? {
            let item = item?;
            let d = item
                .downcast::<PyDict>()
                .map_err(|_| PyValueError::new_err("snapshot must be a dict"))?;
            let eid: String = dict_get_opt!(py, d, "entity_id").unwrap_or_default();
            if eid.is_empty() {
                continue;
            }
            let attrs_opt = d.get_item(pyo3::intern!(py, "attributes"))?;
            let clean_attrs = py_mapping_to_sanitized_attrs(attrs_opt.as_ref())?;
            let snap = DeviceStateSnapshot {
                entity_id: eid.clone(),
                did: dict_get_opt!(py, d, "did").unwrap_or_default(),
                name: dict_get_opt!(py, d, "name").unwrap_or_default(),
                room: dict_get_opt!(py, d, "room").unwrap_or_default(),
                domain: dict_get_opt!(py, d, "domain").unwrap_or_default(),
                aliases: extract_str_list_from_dict(d, pyo3::intern!(py, "aliases"))?,
                state: dict_get_opt!(py, d, "state").unwrap_or_else(|| "unknown".to_string()),
                attributes: clean_attrs,
                ranges: Value::Object(Map::new()),
                fast_path: dict_get_opt!(py, d, "fast_path").unwrap_or(false),
                updated_at_ms: dict_get_int_opt!(py, d, "updated_at_ms").unwrap_or_else(current_epoch_ms),
                revision: dict_get_int_opt!(py, d, "revision").unwrap_or(0),
            };
            let meta = match metas.get_item(&eid)? {
                Some(m_obj) => {
                    if let Ok(md) = m_obj.downcast::<PyDict>() {
                        meta_from_py_dict(md)?
                    } else {
                        EntityMetaRecord::default()
                    }
                }
                None => EntityMetaRecord {
                    did: snap.did.clone(),
                    name: snap.name.clone(),
                    room: snap.room.clone(),
                    area_id: dict_get_opt!(py, d, "area_id").unwrap_or_default(),
                    area_name: dict_get_opt!(py, d, "area_name").unwrap_or_default(),
                    domain: snap.domain.clone(),
                    aliases: snap.aliases.clone(),
                    labels: extract_str_list_from_dict(d, pyo3::intern!(py, "labels"))?,
                    platform: dict_get_opt!(py, d, "platform").unwrap_or_default(),
                    filtered_out: false,
                    bridge_only: false,
                },
            };
            batch.push((snap, meta));
        }
        py.allow_threads(|| self.inner.sync_full_snapshots(tag, batch));
        Ok(())
    }

    #[pyo3(signature = (max_items=128, now_mono_ms=None, self_ctx_ttl_ms=2500))]
    pub fn drain_prepared_lanes_py<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_items: usize,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] now_mono_ms: Option<u64>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] self_ctx_ttl_ms: u64,
    ) -> PyResult<Bound<'py, PyList>> {
        let mono_ms = now_mono_ms.unwrap_or_else(monotonic_ms);
        let lanes = py.allow_threads(|| {
            self.inner
                .drain_prepared_command_lanes(max_items, mono_ms, self_ctx_ttl_ms)
        });
        let out_lanes = PyList::empty_bound(py);
        for lane in lanes {
            let py_lane = PyList::empty_bound(py);
            for item in lane {
                let d = PyDict::new_bound(py);
                dict_set!(py, d, "id", item.cmd.id);
                dict_set!(py, d, "entity_id", &item.cmd.entity_id);
                dict_set!(py, d, "did", &item.cmd.did);
                dict_set!(py, d, "domain", &item.cmd.domain);
                dict_set!(py, d, "service", &item.cmd.service);
                dict_set!(py, d, "params", serde_map_to_py_dict(py, &item.cmd.params)?);
                dict_set!(py, d, "origin", item.cmd.origin.as_str());
                dict_set!(py, d, "context_id", &item.cmd.context_id);
                dict_set!(py, d, "fast_path", item.cmd.fast_path);
                dict_set!(py, d, "ts_ms", item.cmd.ts_ms);
                dict_set!(py, d, "generation", item.cmd.generation);
                dict_set!(py, d, "bridge_only", item.bridge_only);
                dict_set!(py, d, "ha_context_id", &item.ha_context_id);
                match item.fast_path_action {
                    FastPathAction::NotHandled => dict_set!(py, d, "fast_action", py.None()),
                    FastPathAction::WriteBool {
                        did,
                        siid,
                        piid,
                        value,
                    } => {
                        dict_set!(py, d, "fast_action", ("bool", did, siid, piid, value));
                    }
                    FastPathAction::WriteTemp {
                        did,
                        siid,
                        piid,
                        value,
                        is_int,
                    } => {
                        if is_int {
                            dict_set!(
                                py,
                                d,
                                "fast_action",
                                ("temp", did, siid, piid, value as i64)
                            );
                        } else {
                            dict_set!(py, d, "fast_action", ("temp", did, siid, piid, value));
                        }
                    }
                }
                py_lane.append(d)?;
            }
            out_lanes.append(py_lane)?;
        }
        Ok(out_lanes)
    }

    #[pyo3(signature = (ctx_id, ttl_ms=2500, now_mono_ms=None))]
    pub fn register_self_context(
        &self,
        ctx_id: String,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] ttl_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] now_mono_ms: Option<u64>,
    ) {
        let mono_ms = now_mono_ms.unwrap_or_else(monotonic_ms);
        self.inner.register_self_context(ctx_id, mono_ms, ttl_ms);
    }

    #[pyo3(signature = (ttl_ms=2500, now_mono_ms=None))]
    pub fn generate_self_context(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] ttl_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] now_mono_ms: Option<u64>,
    ) -> String {
        let mono_ms = now_mono_ms.unwrap_or_else(monotonic_ms);
        self.inner
            .generate_and_register_self_context(mono_ms, ttl_ms)
    }

    #[pyo3(signature = (ctx_id, now_mono_ms=None))]
    pub fn check_self_context(
        &self,
        ctx_id: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] now_mono_ms: Option<u64>,
    ) -> bool {
        let mono_ms = now_mono_ms.unwrap_or_else(monotonic_ms);
        self.inner.check_self_context(ctx_id, mono_ms)
    }

    pub fn clear_self_contexts(&self) {
        self.inner.clear_self_contexts();
    }

    #[pyo3(signature = (eids=None))]
    pub fn set_tracked_entities(&self, eids: Option<&Bound<'_, PyAny>>) -> PyResult<()> {
        match eids {
            None => self.inner.set_tracked_entities(None),
            Some(obj) if obj.is_none() => self.inner.set_tracked_entities(None),
            Some(obj) => {
                let mut set = FxHashSet::default();
                for item in obj.iter()? {
                    let s = item?.str()?.to_string_lossy().trim().to_string();
                    if !s.is_empty() {
                        set.insert(s);
                    }
                }
                self.inner.set_tracked_entities(Some(set));
            }
        }
        Ok(())
    }

    pub fn tracked_entities<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PySet>>> {
        match self.inner.tracked_entities() {
            None => Ok(None),
            Some(list) => Ok(Some(PySet::new_bound(py, &list)?)),
        }
    }

    pub fn is_entity_tracked(&self, eid: &str) -> bool {
        self.inner.is_entity_tracked(eid)
    }

    #[pyo3(signature = (hap_enabled, hap_filters=Vec::new(), matter_filter=None, gemini_allowlist=None))]
    pub fn configure_dynamic_filters(
        &self,
        hap_enabled: bool,
        hap_filters: Vec<PyCompiledEntityFilter>,
        matter_filter: Option<PyCompiledEntityFilter>,
        gemini_allowlist: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<()> {
        let allow_opt = match gemini_allowlist {
            None => None,
            Some(obj) if obj.is_none() => None,
            Some(obj) => {
                let mut s = FxHashSet::default();
                for item in obj.iter()? {
                    let v = item?.str()?.to_string_lossy().trim().to_string();
                    if !v.is_empty() {
                        s.insert(v);
                    }
                }
                Some(s)
            }
        };
        self.inner.configure_dynamic_filters(
            hap_enabled,
            hap_filters.into_iter().map(|f| f.inner).collect(),
            matter_filter.map(|f| f.inner),
            allow_opt,
        );
        Ok(())
    }

    #[pyo3(signature = (allowlist=None))]
    pub fn set_gemini_allowlist(&self, allowlist: Option<&Bound<'_, PyAny>>) -> PyResult<()> {
        let allow_opt = match allowlist {
            None => None,
            Some(obj) if obj.is_none() => None,
            Some(obj) => {
                let mut s = FxHashSet::default();
                for item in obj.iter()? {
                    let v = item?.str()?.to_string_lossy().trim().to_string();
                    if !v.is_empty() {
                        s.insert(v);
                    }
                }
                Some(s)
            }
        };
        self.inner.set_gemini_allowlist(allow_opt);
        Ok(())
    }

    pub fn is_gemini_allowed(&self, eid: &str) -> bool {
        self.inner.is_gemini_allowed(eid)
    }

    pub fn upsert_entity_meta(&self, eid: String, meta: &Bound<'_, PyDict>) -> PyResult<()> {
        self.inner.upsert_entity_meta(eid, meta_from_py_dict(meta)?);
        Ok(())
    }

    pub fn mark_entity_filtered_out(&self, py: Python<'_>, eid: &str) -> bool {
        py.allow_threads(|| self.inner.mark_entity_filtered_out(eid))
    }

    pub fn get_entity_meta<'py>(
        &self,
        py: Python<'py>,
        eid: &str,
    ) -> PyResult<Option<Bound<'py, PyDict>>> {
        match self.inner.get_entity_meta(eid) {
            Some(m) => Ok(Some(meta_to_py_dict(py, &m)?)),
            None => Ok(None),
        }
    }

    pub fn replace_did_index(&self, pairs: Vec<(String, String)>) {
        self.inner.replace_did_index(pairs);
    }

    pub fn eids_for_did(&self, did: &str) -> Option<Vec<String>> {
        self.inner.eids_for_did(did)
    }

    pub fn set_did_eids(&self, did: String, eids: Vec<String>) {
        self.inner.set_did_eids(did, eids);
    }

    #[pyo3(signature = (eid, did, on_prop=None, temp_prop=None))]
    pub fn upsert_fast_path(
        &self,
        eid: String,
        did: String,
        on_prop: Option<(u32, u32, bool, String)>,
        temp_prop: Option<(u32, u32, String)>,
    ) {
        self.inner.upsert_fast_path(
            eid,
            FastPathSpec {
                did,
                on_prop: on_prop.map(|(s, p, inv, f)| (s, p, inv, FastPathPropFmt::parse(&f))),
                temp_prop: temp_prop.map(|(s, p, f)| (s, p, FastPathPropFmt::parse(&f))),
            },
        );
    }

    #[pyo3(signature = (did, on_prop, temp_prop, service, params))]
    pub fn resolve_fast_path_py<'py>(
        &self,
        py: Python<'py>,
        did: &str,
        on_prop: Option<(u32, u32, bool, String)>,
        temp_prop: Option<(u32, u32, String)>,
        service: &str,
        params: &Bound<'py, PyAny>,
    ) -> PyResult<PyObject> {
        let params_map = match py_any_to_serde_val(params, 0)? {
            Value::Object(m) => m,
            _ => Map::new(),
        };
        let spec = FastPathSpec {
            did: did.to_string(),
            on_prop: on_prop.map(|(s, p, inv, f)| (s, p, inv, FastPathPropFmt::parse(&f))),
            temp_prop: temp_prop.map(|(s, p, f)| (s, p, FastPathPropFmt::parse(&f))),
        };
        Ok(match spec.resolve(service, &params_map) {
            FastPathAction::NotHandled => py.None(),
            FastPathAction::WriteBool {
                did,
                siid,
                piid,
                value,
            } => ("bool", did, siid, piid, value).into_py(py),
            FastPathAction::WriteTemp {
                did,
                siid,
                piid,
                value,
                is_int,
            } => {
                if is_int {
                    ("temp", did, siid, piid, value as i64).into_py(py)
                } else {
                    ("temp", did, siid, piid, value).into_py(py)
                }
            }
        })
    }

    #[pyo3(signature = (eid=None))]
    pub fn invalidate_entity(&self, eid: Option<&str>) {
        self.inner.invalidate_entity(eid);
    }

    pub fn get_last_pushed<'py>(
        &self,
        py: Python<'py>,
        eid: &str,
    ) -> PyResult<Option<(String, Bound<'py, PyDict>)>> {
        match self.inner.get_last_pushed(eid) {
            Some((st, map)) => Ok(Some((st, serde_map_to_py_dict(py, &map)?))),
            None => Ok(None),
        }
    }

    pub fn all_last_pushed_eids(&self) -> Vec<String> {
        self.inner.all_last_pushed_eids()
    }

    pub fn drop_last_pushed(&self, eid: &str) -> bool {
        self.inner.drop_last_pushed(eid)
    }

    pub fn reset(&self) {
        self.inner.reset();
    }

    pub fn stats<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let s = self.inner.stats();
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "events_total", s.events_total);
        dict_set!(py, d, "echo_ctx_dropped", s.echo_ctx_dropped);
        dict_set!(py, d, "untracked_dropped", s.untracked_dropped);
        dict_set!(py, d, "registry_filtered_dropped", s.registry_filtered_dropped);
        dict_set!(py, d, "unchanged_dropped", s.unchanged_dropped);
        dict_set!(py, d, "state_pushed", s.state_pushed);
        dict_set!(py, d, "devices_removed", s.devices_removed);
        dict_set!(py, d, "dynamic_admissions", s.dynamic_admissions);
        Ok(d)
    }
}

#[pyfunction]
pub fn curator_assign_clusters_py(
    py: Python<'_>,
    records: Vec<(
        String,
        String,
        String,
        String,
        String,
        Vec<String>,
        String,
        String,
        String,
        String,
        bool,
    )>,
    light_to_switch: Vec<(String, String)>,
) -> Vec<(String, String)> {
    py.allow_threads(|| {
        let inputs: Vec<CuratorClusterInput> = records
            .into_iter()
            .map(
                |(
                    entity_id,
                    platform,
                    device_id,
                    via_device_id,
                    mac,
                    strong_ids,
                    area_id,
                    model,
                    manufacturer,
                    device_name,
                    disabled_or_hidden,
                )| CuratorClusterInput {
                    entity_id,
                    platform,
                    device_id,
                    via_device_id,
                    mac,
                    strong_ids,
                    area_id,
                    model,
                    manufacturer,
                    device_name,
                    disabled_or_hidden,
                },
            )
            .collect();
        curator_assign_clusters(&inputs, &light_to_switch)
    })
}

#[pyfunction]
#[pyo3(signature = (raw=None))]
pub fn sanitize_ha_attrs_py<'py>(
    py: Python<'py>,
    raw: Option<&Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyDict>> {
    let map = py_mapping_to_sanitized_attrs(raw)?;
    serde_map_to_py_dict(py, &map)
}


#[pyfunction]
pub fn classify_and_tally_device_py<'py>(
    py: Python<'py>,
    model: &str,
    urn: &str,
    ent_rows: &Bound<'py, PyAny>,
) -> PyResult<(Bound<'py, PyString>, Bound<'py, PyDict>)> {
    let k_plat = pyo3::intern!(py, "platform");
    let k_cat = pyo3::intern!(py, "entity_category");
    let k_dc = pyo3::intern!(py, "device_class");
    let k_prim = pyo3::intern!(py, "primary");
    let k_dis = pyo3::intern!(py, "disabled");

    let mut owned_strs: Vec<(String, Option<String>, Option<String>, bool, bool)> = Vec::new();
    for item in ent_rows.iter()? {
        let item = item?;
        let Ok(d) = item.downcast::<PyDict>() else { continue };
        let plat: String = match d.get_item(k_plat)? {
            Some(v) if !v.is_none() => v.extract::<String>().unwrap_or_default(),
            _ => String::new(),
        };
        let ec: Option<String> = match d.get_item(k_cat)? {
            Some(v) if !v.is_none() => v.extract::<String>().ok(),
            _ => None,
        };
        let dc: Option<String> = match d.get_item(k_dc)? {
            Some(v) if !v.is_none() => v.extract::<String>().ok(),
            _ => None,
        };
        let prim: bool = match d.get_item(k_prim)? {
            Some(v) => v.is_truthy().unwrap_or(false),
            None => false,
        };
        let dis: bool = match d.get_item(k_dis)? {
            Some(v) => v.is_truthy().unwrap_or(false),
            None => false,
        };
        owned_strs.push((plat, ec, dc, prim, dis));
    }

    let briefs: Vec<smartcore_omni::EntityBrief<'_>> = owned_strs
        .iter()
        .map(|(plat, ec, dc, prim, dis)| smartcore_omni::EntityBrief {
            platform: plat.as_str(),
            entity_category: ec.as_deref(),
            device_class: dc.as_deref(),
            primary: *prim,
            disabled: *dis,
        })
        .collect();

    let summary = smartcore_omni::classify_and_tally_device(model, urn, &briefs);
    let grp = PyDict::new_bound(py);
    dict_set!(py, grp, "control", summary.control_count);
    dict_set!(py, grp, "sensor", summary.sensor_count);
    dict_set!(py, grp, "config", summary.config_count);
    dict_set!(py, grp, "diagnostic", summary.diagnostic_count);
    Ok((PyString::new_bound(py, summary.category), grp))
}

fn py_to_prop_scalar(val: &Bound<'_, PyAny>) -> smartcore_omni::PropScalar {
    use pyo3::types::{PyBool, PyFloat, PyInt};
    use smartcore_omni::PropScalar;

    if val.is_none() {
        PropScalar::Null
    } else if val.is_instance_of::<PyBool>() {
        PropScalar::Bool(val.extract::<bool>().unwrap_or(false))
    } else if val.is_instance_of::<PyInt>() {
        if let Ok(i) = val.extract::<i64>() {
            PropScalar::Int(i)
        } else if let Ok(f) = val.extract::<f64>() {
            PropScalar::Float(f)
        } else {
            PropScalar::ComplexHash(0)
        }
    } else if val.is_instance_of::<PyFloat>() {
        match val.extract::<f64>() {
            Ok(f) if f.is_finite() => PropScalar::Float(f),
            _ => PropScalar::ComplexHash(0),
        }
    } else if let Ok(s) = val.downcast::<PyString>() {
        if let Ok(rs) = s.to_str() {
            PropScalar::Str(rs.into())
        } else {
            PropScalar::ComplexHash(0)
        }
    } else if let Ok(repr_s) = val.repr() {
        let mut h = crate::py_util::FNV1A64_INIT;
        if let Ok(rs) = repr_s.to_str() {
            h = crate::py_util::fnv1a64_update(h, rs.as_bytes());
        }
        PropScalar::ComplexHash(h)
    } else {
        PropScalar::ComplexHash(0)
    }
}

#[pyclass(name = "NativeMiotPropStore")]
pub struct PyNativeMiotPropStore {
    inner: smartcore_omni::MiotPropStore,
}

#[pymethods]
impl PyNativeMiotPropStore {
    #[new]
    #[pyo3(signature = (max_total_slots = 131072))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_total_slots: usize,
    ) -> Self {
        Self {
            inner: smartcore_omni::MiotPropStore::new(max_total_slots),
        }
    }

    #[pyo3(signature = (did, siid, piid, val, ts, source_tag = 0, float_eps = 0.0))]
    pub fn ingest(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] siid: i32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] piid: i32,
        val: &Bound<'_, PyAny>,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] ts: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] source_tag: u8,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] float_eps: f64,
    ) -> u8 {
        let scalar = py_to_prop_scalar(val);
        self.inner.ingest(did, siid, piid, scalar, ts, source_tag, float_eps)
    }

    pub fn invalidate_key(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] siid: i32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] piid: i32,
    ) -> bool {
        self.inner.invalidate_key(did, siid, piid)
    }

    pub fn forget_device(&self, did: &str) -> usize {
        self.inner.forget_device(did)
    }

    pub fn clear(&self) {
        self.inner.clear();
    }

    pub fn device_len(&self, did: &str) -> usize {
        self.inner.device_len(did)
    }

    pub fn get_scalar(
        &self,
        py: Python<'_>,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] siid: i32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] piid: i32,
    ) -> Option<(PyObject, f64, u8)> {
        use smartcore_omni::PropScalar;

        let (val, ts, tag) = self.inner.get(did, siid, piid)?;
        let py_val = match val {
            PropScalar::Null | PropScalar::ComplexHash(_) => py.None(),
            PropScalar::Bool(b) => b.into_py(py),
            PropScalar::Int(i) => i.into_py(py),
            PropScalar::Float(f) => f.into_py(py),
            PropScalar::Str(s) => (&*s).into_py(py),
        };
        Some((py_val, ts, tag))
    }

    /// Fast read-path lookup returning `Some((true, scalar_or_none))` for scalar/null values,
    /// `Some((false, None))` for `ComplexHash` slots (caller falls back to Python dict), or `None` if absent.
    pub fn lookup_scalar(
        &self,
        py: Python<'_>,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] siid: i32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] piid: i32,
    ) -> Option<(bool, PyObject)> {
        use smartcore_omni::PropScalar;

        let (val, _, _) = self.inner.get(did, siid, piid)?;
        match val {
            PropScalar::Null => Some((true, py.None())),
            PropScalar::Bool(b) => Some((true, b.into_py(py))),
            PropScalar::Int(i) => Some((true, i.into_py(py))),
            PropScalar::Float(f) => Some((true, f.into_py(py))),
            PropScalar::Str(s) => Some((true, (&*s).into_py(py))),
            PropScalar::ComplexHash(_) => Some((false, py.None())),
        }
    }

    /// Return `{ (siid, piid): value }` directly from the sharded Rust store when all stored
    /// properties of `did` are scalar/null, or `None` if empty or any slot is `ComplexHash`.
    pub fn device_scalars<'py>(
        &self,
        py: Python<'py>,
        did: &str,
    ) -> PyResult<Option<Bound<'py, PyDict>>> {
        use smartcore_omni::PropScalar;

        let items = self.inner.device_scalars(did);
        if items.is_empty() {
            return Ok(None);
        }
        let d = PyDict::new_bound(py);
        for (siid, piid, val) in items {
            let py_val = match val {
                PropScalar::Null => py.None(),
                PropScalar::Bool(b) => b.into_py(py),
                PropScalar::Int(i) => i.into_py(py),
                PropScalar::Float(f) => f.into_py(py),
                PropScalar::Str(s) => (&*s).into_py(py),
                PropScalar::ComplexHash(_) => return Ok(None),
            };
            d.set_item((siid, piid), py_val)?;
        }
        Ok(Some(d))
    }

    pub fn stats<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let (changed, unchanged, stale) = self.inner.stats();
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "changed", changed);
        dict_set!(py, d, "unchanged", unchanged);
        dict_set!(py, d, "stale", stale);
        dict_set!(py, d, "slots", self.inner.len());
        Ok(d)
    }

    pub fn __len__(&self) -> usize {
        self.inner.len()
    }
}

#[pyclass(name = "NativePropDirtyCoalescer")]
pub struct PyNativePropDirtyCoalescer {
    inner: smartcore_omni::PropDirtyCoalescer,
}

#[pymethods]
impl PyNativePropDirtyCoalescer {
    #[new]
    pub fn new() -> Self {
        Self {
            inner: smartcore_omni::PropDirtyCoalescer::new(),
        }
    }

    pub fn mark_dirty(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] siid: i32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] piid: i32,
    ) -> (bool, usize) {
        self.inner.mark_dirty(did, siid, piid)
    }

    pub fn forget_device(&self, did: &str) -> bool {
        self.inner.forget_device(did)
    }

    pub fn pending_devices(&self) -> usize {
        self.inner.pending_devices()
    }

    pub fn drain<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let batch = py.allow_threads(|| self.inner.drain());
        let out = PyList::empty_bound(py);
        for (did, pairs) in batch {
            let pair_list = PyList::new_bound(py, pairs);
            out.append((PyString::new_bound(py, &did), pair_list))?;
        }
        Ok(out)
    }

    pub fn clear(&self) {
        self.inner.clear();
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("INGEST_NOOP", INGEST_NOOP)?;
    m.add("INGEST_PUSHED", INGEST_PUSHED)?;
    m.add("INGEST_REMOVED", INGEST_REMOVED)?;
    m.add("INGEST_NEED_META", INGEST_NEED_META)?;
    m.add("INGEST_ADMITTED_HAP", INGEST_ADMITTED_HAP)?;
    m.add("INGEST_ADMITTED_MATTER", INGEST_ADMITTED_MATTER)?;
    m.add("PROP_INGEST_STALE", smartcore_omni::PROP_INGEST_STALE)?;
    m.add("PROP_INGEST_UNCHANGED", smartcore_omni::PROP_INGEST_UNCHANGED)?;
    m.add("PROP_INGEST_CHANGED", smartcore_omni::PROP_INGEST_CHANGED)?;
    m.add_class::<PyCompiledEntityFilter>()?;
    m.add_class::<PyOmniStateEngine>()?;
    m.add_class::<PyNativeMiotPropStore>()?;
    m.add_class::<PyNativePropDirtyCoalescer>()?;
    m.add_function(wrap_pyfunction!(curator_assign_clusters_py, m)?)?;
    m.add_function(wrap_pyfunction!(sanitize_ha_attrs_py, m)?)?;
    m.add_function(wrap_pyfunction!(classify_and_tally_device_py, m)?)?;
    Ok(())
}
