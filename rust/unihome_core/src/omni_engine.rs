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

mod part_1;
#[allow(unused_imports)]
use self::part_1::*;
pub use self::part_1::curator_assign_clusters_py;
pub use self::part_1::sanitize_ha_attrs_py;
pub use self::part_1::register;
