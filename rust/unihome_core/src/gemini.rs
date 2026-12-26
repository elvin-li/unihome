use std::collections::HashSet;

use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;
use smartcore_gemini::{GeminiConfig, GeminiEngine as InnerGeminiEngine};

use crate::omni::OmniSwitchboard;
use crate::py_util::dict_set;

#[pyclass]
pub struct GeminiEngine {
    inner: InnerGeminiEngine,
}

#[pymethods]
impl GeminiEngine {
    #[new]
    #[pyo3(signature = (config_json, switchboard))]
    pub fn new(py: Python<'_>, config_json: &str, switchboard: &OmniSwitchboard) -> PyResult<Self> {
        let sb_inner = switchboard.inner.clone();
        let sb_rt = switchboard.runtime.clone();
        let inner = crate::py_util::init_engine_from_json(
            py,
            || {
                if config_json.trim().is_empty() || config_json.trim() == "{}" {
                    Ok(GeminiConfig::default())
                } else {
                    serde_json::from_str::<GeminiConfig>(config_json)
                        .map_err(|e| format!("invalid GeminiConfig JSON: {e}"))
                }
            },
            |cfg| {
                InnerGeminiEngine::new(cfg, sb_inner, sb_rt)
                    .map_err(|e| format!("GeminiEngine init failed: {e}"))
            },
        )?;
        Ok(Self { inner })
    }

    pub fn start(&self, py: Python<'_>) -> PyResult<()> {
        py.allow_threads(|| self.inner.start())
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn stop(&self, py: Python<'_>) {
        py.allow_threads(|| self.inner.stop());
    }

    pub fn sync_graph(&self, py: Python<'_>) -> usize {
        py.allow_threads(|| self.inner.sync_graph())
    }

    pub fn update_config_json(&self, py: Python<'_>, config_json: &str) -> PyResult<()> {
        py.allow_threads(|| -> Result<(), String> {
            let cfg: GeminiConfig = serde_json::from_str(config_json)
                .map_err(|e| format!("invalid GeminiConfig JSON: {e}"))?;
            self.inner.update_config(cfg);
            Ok(())
        })
        .map_err(PyValueError::new_err)
    }

    #[pyo3(signature = (max_chars=24000, exposed_entities=None))]
    pub fn compile_compact_context<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_chars: usize,
        exposed_entities: Option<Vec<String>>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let rep = py.allow_threads(|| {
            let set: Option<HashSet<String>> = exposed_entities.map(|v| {
                let mut out = HashSet::with_capacity(v.len().saturating_mul(2));
                for s in v {
                    out.insert(s.to_ascii_lowercase());
                    out.insert(s);
                }
                out
            });
            self.inner
                .graph()
                .compile_compact_context(max_chars, set.as_ref())
        });
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "text", rep.text);
        dict_set!(py, d, "entity_count", rep.entity_count);
        dict_set!(py, d, "device_count", rep.entity_count);
        dict_set!(py, d, "total_entities", rep.total_entities);
        dict_set!(py, d, "truncated", rep.truncated);
        dict_set!(py, d, "char_count", rep.char_count);
        dict_set!(py, d, "token_estimate_compact", rep.token_estimate_compact);
        dict_set!(py, d, "token_estimate_verbose_baseline", rep.token_estimate_verbose_baseline);
        dict_set!(py, d, "compression_pct", rep.compression_pct);
        Ok(d)
    }

    #[pyo3(signature = (text, lang="zh", skip_llm=false))]
    pub fn process_command_json(
        &self,
        py: Python<'_>,
        text: &str,
        lang: &str,
        skip_llm: bool,
    ) -> PyResult<String> {
        py.allow_threads(|| {
            let outcome = self
                .inner
                .process_command(text, lang, skip_llm)
                .map_err(|e| PyRuntimeError::new_err(format!("Gemini command failed: {e}")))?;
            serde_json::to_string(&outcome).map_err(|e| PyRuntimeError::new_err(e.to_string()))
        })
    }

    #[pyo3(signature = (text, lang="zh"))]
    pub fn match_fast_intent_json(
        &self,
        py: Python<'_>,
        text: &str,
        lang: &str,
    ) -> PyResult<String> {
        py.allow_threads(|| {
            let outcome = self.inner.match_fast_intent_dry_run(text, lang);
            serde_json::to_string(&outcome).map_err(|e| PyRuntimeError::new_err(e.to_string()))
        })
    }

    pub fn list_delayed_actions_json(&self, py: Python<'_>) -> PyResult<String> {
        py.allow_threads(|| {
            let items = self.inner.list_delayed_actions();
            serde_json::to_string(&items).map_err(|e| PyRuntimeError::new_err(e.to_string()))
        })
    }

    pub fn drain_delayed_actions_json(&self, py: Python<'_>) -> PyResult<String> {
        py.allow_threads(|| {
            let items = self.inner.drain_delayed_actions();
            serde_json::to_string(&items).map_err(|e| PyRuntimeError::new_err(e.to_string()))
        })
    }

    pub fn metrics<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let (m, active_delayed) =
            py.allow_threads(|| (self.inner.metrics(), self.inner.pending_delayed_count()));
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "fast_hits", m.fast_hits);
        dict_set!(py, d, "fast_misses", m.fast_misses);
        dict_set!(py, d, "llm_calls", m.llm_calls);
        dict_set!(py, d, "llm_errors", m.llm_errors);
        dict_set!(py, d, "avg_fast_us", m.avg_fast_us);
        dict_set!(py, d, "avg_llm_ms", m.avg_llm_ms);
        dict_set!(py, d, "tokens_saved_est", m.tokens_saved_est);
        dict_set!(py, d, "last_compression_pct", m.last_compression_pct);
        dict_set!(py, d, "graph_devices", m.graph_devices);
        dict_set!(py, d, "active_delayed_actions", active_delayed);
        Ok(d)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<GeminiEngine>()?;
    Ok(())
}
