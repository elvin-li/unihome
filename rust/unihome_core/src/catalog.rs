use crate::py_util::{dict_set, maybe_allow_threads, py_any_to_serde_val, serde_val_to_py, BytesLike};
use catalog_engine::{extract_entity_slot_specs, CachedCatalog, CompiledMiioModel, Miio2MiotEngine, DEFAULT_CACHE_MAX_BYTES};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
use std::sync::{Arc, OnceLock};

#[inline]
fn with_prefixed_key<R>(prefix: &str, suffix: &str, f: impl FnOnce(&str) -> R) -> R {
    let total = prefix.len() + suffix.len();
    if total <= 128 {
        let mut buf = [0u8; 128];
        buf[..prefix.len()].copy_from_slice(prefix.as_bytes());
        buf[prefix.len()..total].copy_from_slice(suffix.as_bytes());
        let s = std::str::from_utf8(&buf[..total]).expect("prefix and suffix are valid UTF-8");
        f(s)
    } else {
        let mut s = String::with_capacity(total);
        s.push_str(prefix);
        s.push_str(suffix);
        f(&s)
    }
}

#[inline]
fn get_prefixed_arc(py: Python<'_>, prefix: &str, suffix: &str) -> PyResult<Option<Arc<[u8]>>> {
    let cat = global_catalog()?;
    with_prefixed_key(prefix, suffix, |k| py.allow_threads(|| cat.get_json_arc(k)))
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))
}

static EMBEDDED_CATALOG: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/unihome_catalog.uhcb"));
static GLOBAL_CATALOG: OnceLock<CachedCatalog> = OnceLock::new();
static GLOBAL_MIIO2MIOT: OnceLock<Miio2MiotEngine> = OnceLock::new();

fn global_miio2miot() -> &'static Miio2MiotEngine {
    GLOBAL_MIIO2MIOT.get_or_init(Miio2MiotEngine::new)
}

fn lookup_compiled_miio(model: &str) -> PyResult<Option<Arc<CompiledMiioModel>>> {
    let cat = global_catalog()?;
    Ok(global_miio2miot().get_compiled(model, |m_low| {
        with_prefixed_key("miio:", m_low, |k| cat.get_json_arc(k).ok().flatten())
    }))
}

fn global_catalog() -> PyResult<&'static CachedCatalog> {
    if let Some(c) = GLOBAL_CATALOG.get() {
        return Ok(c);
    }
    let cat = CachedCatalog::with_limits(EMBEDDED_CATALOG, 64, DEFAULT_CACHE_MAX_BYTES)
        .map_err(|e| PyRuntimeError::new_err(format!("failed to load rodata catalog: {e}")))?;
    let _ = GLOBAL_CATALOG.set(cat);
    Ok(GLOBAL_CATALOG.get().expect("catalog initialized"))
}

#[pyclass]
pub struct CatalogEngine;

#[pymethods]
impl CatalogEngine {
    #[new]
    pub fn new() -> PyResult<Self> {
        let _ = global_catalog()?;
        Ok(Self)
    }

    pub fn get_json_bytes<'py>(&self, py: Python<'py>, key: &str) -> PyResult<Option<Bound<'py, PyBytes>>> {
        let cat = global_catalog()?;
        let res = py
            .allow_threads(|| cat.get_json_arc(key))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
        Ok(res.map(|arc| PyBytes::new_bound(py, &arc)))
    }

    pub fn get_model_urn<'py>(&self, py: Python<'py>, model: &str) -> PyResult<Option<Bound<'py, PyString>>> {
        let res = get_prefixed_arc(py, "urn:", model)?;
        match res {
            Some(bytes) => {
                let s = std::str::from_utf8(&bytes)
                    .map_err(|e| PyValueError::new_err(e.to_string()))?;
                Ok(Some(PyString::new_bound(py, s)))
            }
            None => Ok(None),
        }
    }

    pub fn get_miio_entry_bytes<'py>(
        &self,
        py: Python<'py>,
        model_lower: &str,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        Ok(get_prefixed_arc(py, "miio:", model_lower)?.map(|arc| PyBytes::new_bound(py, &arc)))
    }

    pub fn get_spec_patch_bytes<'py>(
        &self,
        py: Python<'py>,
        urn: &str,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        Ok(get_prefixed_arc(py, "patch:", urn)?.map(|arc| PyBytes::new_bound(py, &arc)))
    }

    pub fn get_product_name_bytes<'py>(
        &self,
        py: Python<'py>,
        model: &str,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        Ok(get_prefixed_arc(py, "pname:", model)?.map(|arc| PyBytes::new_bound(py, &arc)))
    }

    pub fn get_customizes_model_bytes<'py>(
        &self,
        py: Python<'py>,
        model_lower: &str,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        Ok(get_prefixed_arc(py, "cust_model:", model_lower)?.map(|arc| PyBytes::new_bound(py, &arc)))
    }

    pub fn get_customizes_entities_bytes<'py>(
        &self,
        py: Python<'py>,
        model_lower: &str,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        Ok(get_prefixed_arc(py, "cust_ent:", model_lower)?.map(|arc| PyBytes::new_bound(py, &arc)))
    }

    pub fn get_customizes_globs_bytes<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyBytes>>> {
        self.get_json_bytes(py, "__meta__:cust_globs")
    }

    pub fn get_customizes_known_models_bytes<'py>(
        &self,
        py: Python<'py>,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        self.get_json_bytes(py, "__meta__:cust_known_models")
    }

    pub fn lookup_xg3<'py>(
        &self,
        py: Python<'py>,
        key: &str,
        is_int: bool,
    ) -> PyResult<Option<(usize, usize, Bound<'py, PyBytes>)>> {
        if key.is_empty() {
            return Ok(None);
        }
        let pair_arc = if is_int {
            get_prefixed_arc(py, "xg3_int:", key)?
        } else {
            let exact = get_prefixed_arc(py, "xg3_exact:", key)?;
            if exact.is_some() {
                exact
            } else {
                let low = key.to_ascii_lowercase();
                get_prefixed_arc(py, "xg3_low:", &low)?
            }
        };
        let Some(pair_bytes) = pair_arc else {
            return Ok(None);
        };
        let Ok(s) = std::str::from_utf8(&pair_bytes) else {
            return Ok(None);
        };
        let trimmed = s.trim().trim_start_matches('[').trim_end_matches(']');
        let Some((p_str, m_str)) = trimmed.split_once(',') else {
            return Ok(None);
        };
        let (Ok(pidx), Ok(midx)) = (p_str.trim().parse::<usize>(), m_str.trim().parse::<usize>()) else {
            return Ok(None);
        };
        let prof_arc = get_prefixed_arc(py, "xg3_prof:", &pidx.to_string())?;
        Ok(prof_arc.map(|arc| (pidx, midx, PyBytes::new_bound(py, &arc))))
    }

    pub fn get_xg3_profile_bytes<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] prof_idx: usize,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        Ok(get_prefixed_arc(py, "xg3_prof:", &prof_idx.to_string())?
            .map(|arc| PyBytes::new_bound(py, &arc)))
    }

    pub fn get_xg3_default<'py>(
        &self,
        py: Python<'py>,
        kind: &str,
    ) -> PyResult<Option<(usize, Bound<'py, PyBytes>)>> {
        if kind.is_empty() {
            return Ok(None);
        }
        let Some(idx_arc) = get_prefixed_arc(py, "xg3_default:", kind)? else {
            return Ok(None);
        };
        let Ok(s) = std::str::from_utf8(&idx_arc) else {
            return Ok(None);
        };
        let Ok(pidx) = s.trim().parse::<usize>() else {
            return Ok(None);
        };
        let prof_arc = get_prefixed_arc(py, "xg3_prof:", &pidx.to_string())?;
        Ok(prof_arc.map(|arc| (pidx, PyBytes::new_bound(py, &arc))))
    }

    #[pyo3(signature = (kind = None))]
    pub fn get_xg3_models_bytes<'py>(
        &self,
        py: Python<'py>,
        kind: Option<&str>,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        match kind {
            Some(k) if !k.is_empty() => {
                Ok(get_prefixed_arc(py, "xg3_models:", k)?.map(|arc| PyBytes::new_bound(py, &arc)))
            }
            _ => self.get_json_bytes(py, "__meta__:xg3_models"),
        }
    }

    pub fn get_xg3_meta_bytes<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyBytes>>> {
        self.get_json_bytes(py, "__meta__:xg3_meta")
    }

    pub fn get_xg3_count(&self, py: Python<'_>) -> PyResult<usize> {
        py.allow_threads(|| {
            let cat = global_catalog()?;
            let Some(arc) = cat
                .get_json_arc("__meta__:xg3_count")
                .map_err(|e| PyRuntimeError::new_err(e.to_string()))?
            else {
                return Ok(0);
            };
            Ok(std::str::from_utf8(&arc)
                .ok()
                .and_then(|s| s.trim().parse::<usize>().ok())
                .unwrap_or(0))
        })
    }

    pub fn get_manifest_bytes<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyBytes>>> {
        self.get_json_bytes(py, "__meta__:manifest")
    }

    pub fn extract_entity_slots<'py>(&self, py: Python<'py>, spec_json: BytesLike) -> PyResult<Bound<'py, PyList>> {
        let slots = maybe_allow_threads!(py, spec_json.len(), extract_entity_slot_specs(&spec_json))
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        let out = PyList::empty_bound(py);
        for s in slots {
            out.append((s.siid, s.piid, s.prop_name, s.format, s.access_mask))?;
        }
        Ok(out)
    }

    pub fn clear_cache(&self) -> PyResult<()> {
        global_catalog()?.clear_cache();
        global_miio2miot().clear_cache();
        Ok(())
    }

    pub fn set_miio_file_overlay(&self, py: Python<'_>, json_bytes: BytesLike) -> PyResult<usize> {
        py.allow_threads(|| global_miio2miot().set_file_overlay_json(&json_bytes))
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    pub fn set_miio_ui_specs(&self, py: Python<'_>, json_bytes: BytesLike) -> PyResult<usize> {
        py.allow_threads(|| global_miio2miot().set_ui_specs_json(&json_bytes))
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    pub fn clear_miio_overlay_cache(&self) {
        global_miio2miot().clear_cache();
    }

    pub fn miio_is_unsupported_legacy(&self, py: Python<'_>, model: &str) -> PyResult<bool> {
        let cm = py.allow_threads(|| lookup_compiled_miio(model))?;
        Ok(cm.is_some_and(|m| m.without_props))
    }

    pub fn miio_model_summary(
        &self,
        py: Python<'_>,
        model: &str,
    ) -> PyResult<Option<(Vec<(u32, u32, String, Option<String>)>, Vec<(u32, u32, String)>)>> {
        let cm = py.allow_threads(|| lookup_compiled_miio(model))?;
        let Some(m) = cm else { return Ok(None) };
        if m.without_props || (m.rules.is_empty() && m.actions.is_empty()) {
            return Ok(None);
        }
        let rules = m
            .rules
            .iter()
            .map(|r| (r.siid, r.piid, r.prop.clone(), r.setter.clone()))
            .collect();
        let actions = m
            .actions
            .iter()
            .map(|a| (a.siid, a.aiid, a.setter.clone()))
            .collect();
        Ok(Some((rules, actions)))
    }

    pub fn miio_decode_prop<'py>(
        &self,
        py: Python<'py>,
        model: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] siid: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] piid: u32,
        raw_val: &Bound<'py, PyAny>,
    ) -> PyResult<Option<PyObject>> {
        let Some(cm) = py.allow_threads(|| lookup_compiled_miio(model))? else {
            return Ok(None);
        };
        if cm.without_props {
            return Ok(None);
        }
        let Some(rule) = cm.rules.iter().find(|r| r.siid == siid && r.piid == piid) else {
            return Ok(None);
        };
        let sv = py_any_to_serde_val(raw_val, 0)?;
        let out = rule.decode(&sv);
        Ok(Some(serde_val_to_py(py, &out)?))
    }

    pub fn miio_encode_prop<'py>(
        &self,
        py: Python<'py>,
        model: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] siid: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] piid: u32,
        val: &Bound<'py, PyAny>,
    ) -> PyResult<Option<(String, PyObject)>> {
        let Some(cm) = py.allow_threads(|| lookup_compiled_miio(model))? else {
            return Ok(None);
        };
        if cm.without_props {
            return Ok(None);
        }
        let Some(rule) = cm.rules.iter().find(|r| r.siid == siid && r.piid == piid) else {
            return Ok(None);
        };
        let sv = py_any_to_serde_val(val, 0)?;
        let Some((method, params)) = rule.encode(&sv) else {
            return Ok(None);
        };
        Ok(Some((method, serde_val_to_py(py, &params)?)))
    }

    pub fn miio_encode_action<'py>(
        &self,
        py: Python<'py>,
        model: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] siid: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] aiid: u32,
        params: &Bound<'py, PyAny>,
    ) -> PyResult<Option<(String, PyObject)>> {
        let Some(cm) = py.allow_threads(|| lookup_compiled_miio(model))? else {
            return Ok(None);
        };
        if cm.without_props {
            return Ok(None);
        }
        let Some(rule) = cm.actions.iter().find(|a| a.siid == siid && a.aiid == aiid) else {
            return Ok(None);
        };
        let mut pvec = Vec::new();
        for item in params.iter()? {
            pvec.push(py_any_to_serde_val(&item?, 0)?);
        }
        let Some((method, out_p)) = rule.encode(&pvec) else {
            return Ok(None);
        };
        Ok(Some((method, serde_val_to_py(py, &out_p)?)))
    }

    pub fn stats<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let st = global_catalog()?.stats();
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "rodata_embedded", true);
        dict_set!(py, d, "total_entries", st.total_entries);
        dict_set!(py, d, "rodata_bytes", st.rodata_bytes);
        dict_set!(py, d, "cache_hits", st.cache_hits);
        dict_set!(py, d, "cache_misses", st.cache_misses);
        dict_set!(py, d, "cached_entries", st.cached_entries);
        dict_set!(py, d, "cache_maxsize", st.cache_maxsize);
        dict_set!(py, d, "cached_bytes", st.cached_bytes);
        dict_set!(py, d, "entry_cached_bytes", st.entry_cached_bytes);
        dict_set!(py, d, "block_cached_entries", st.block_cached_entries);
        dict_set!(py, d, "block_cached_bytes", st.block_cached_bytes);
        dict_set!(py, d, "block_allocated_bytes", st.block_allocated_bytes);
        dict_set!(py, d, "cache_max_bytes", st.cache_max_bytes);
        let total = st.cache_hits + st.cache_misses;
        let hit_pct = if total > 0 {
            ((st.cache_hits as f64) * 1000.0 / (total as f64)).round() / 10.0
        } else {
            0.0
        };
        dict_set!(py, d, "hit_rate_pct", hit_pct);
        Ok(d)
    }
}

#[pyfunction]
pub fn clean_spec_label_py(text: &str) -> String {
    catalog_engine::clean_spec_label(text)
}

#[pyfunction]
pub fn clean_i18n_label_py(text: &str) -> String {
    catalog_engine::clean_i18n_label(text)
}

#[pyfunction]
pub fn shorten_i18n_tag_py(tag: &str) -> Option<String> {
    catalog_engine::shorten_i18n_tag(tag)
}

#[pyfunction]
pub fn fmt_customize_name_py(name: &str) -> String {
    catalog_engine::fmt_customize_name(name)
}

#[pyfunction]
pub fn fnmatch_case_py(pattern: &str, text: &str) -> bool {
    catalog_engine::fnmatch_case(pattern, text)
}

#[pyfunction]
pub fn pattern_specificity_py(pattern: &str, model: &str) -> Option<u32> {
    catalog_engine::pattern_specificity(pattern, model)
}

#[pyfunction]
pub fn normalize_ha_unit_py(unit: &str) -> Option<String> {
    catalog_engine::normalize_ha_unit(unit).map(|c| c.into_owned())
}

#[pyfunction]
pub fn step_precision_py(
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] step: f64,
) -> Option<u8> {
    catalog_engine::step_precision(step)
}

#[pyfunction]
#[pyo3(signature = (name, siid, description = ""))]
pub fn build_service_match_names_py(
    name: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i64>")] siid: i64,
    description: &str,
) -> Vec<String> {
    catalog_engine::build_service_match_names(name, siid, description)
}

#[pyfunction]
#[pyo3(signature = (sname, siid, name, iid, description = "", is_prop = true))]
pub fn build_element_match_names_py(
    sname: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i64>")] siid: i64,
    name: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i64>")] iid: i64,
    description: &str,
    is_prop: bool,
) -> Vec<String> {
    catalog_engine::build_element_match_names(sname, siid, name, iid, description, is_prop)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<CatalogEngine>()?;
    m.add_function(wrap_pyfunction!(clean_spec_label_py, m)?)?;
    m.add_function(wrap_pyfunction!(clean_i18n_label_py, m)?)?;
    m.add_function(wrap_pyfunction!(shorten_i18n_tag_py, m)?)?;
    m.add_function(wrap_pyfunction!(fmt_customize_name_py, m)?)?;
    m.add_function(wrap_pyfunction!(fnmatch_case_py, m)?)?;
    m.add_function(wrap_pyfunction!(pattern_specificity_py, m)?)?;
    m.add_function(wrap_pyfunction!(normalize_ha_unit_py, m)?)?;
    m.add_function(wrap_pyfunction!(step_precision_py, m)?)?;
    m.add_function(wrap_pyfunction!(build_service_match_names_py, m)?)?;
    m.add_function(wrap_pyfunction!(build_element_match_names_py, m)?)?;
    Ok(())
}
