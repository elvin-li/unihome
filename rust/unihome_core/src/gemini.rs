use std::collections::HashSet;

use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;
use rustc_hash::FxHashMap;
use serde_json::Value;
use smartcore_gemini::{
    GeminiConfig, GeminiEngine as InnerGeminiEngine, HomeMemoryStore as InnerHomeMemoryStore,
    HouseholdTask, HouseholdTaskEngine as InnerHouseholdTaskEngine, MemoryKind, VisionGateConfig,
    analyze_luma_diff,
};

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

fn parse_memory_kind(raw: &str) -> MemoryKind {
    match raw.trim().to_ascii_lowercase().as_str() {
        "preference" | "pref" => MemoryKind::Preference,
        "feedback" => MemoryKind::Feedback,
        "habit" => MemoryKind::Habit,
        _ => MemoryKind::Fact,
    }
}

#[pyclass(name = "HomeMemoryStore")]
pub struct PyHomeMemoryStore {
    inner: InnerHomeMemoryStore,
}

#[pymethods]
impl PyHomeMemoryStore {
    #[new]
    #[pyo3(signature = (max_entries=128))]
    pub fn new(max_entries: usize) -> Self {
        Self {
            inner: InnerHomeMemoryStore::new(max_entries),
        }
    }

    pub fn __len__(&self) -> usize {
        self.inner.len()
    }

    #[pyo3(signature = (kind, scope, text, tags=vec![], weight=1.0, entry_id=None, now_ts=0.0))]
    pub fn upsert_json(
        &mut self,
        kind: &str,
        scope: &str,
        text: &str,
        tags: Vec<String>,
        weight: f64,
        entry_id: Option<&str>,
        now_ts: f64,
    ) -> PyResult<String> {
        let entry = self.inner.upsert(
            entry_id,
            parse_memory_kind(kind),
            scope,
            text,
            tags,
            weight,
            now_ts,
        );
        serde_json::to_string(&entry).map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn remove(&mut self, entry_id: &str) -> bool {
        self.inner.remove(entry_id)
    }

    #[pyo3(signature = (query_text, scope=None, now_ts=0.0, top_k=4, half_life_days=30.0))]
    pub fn query_json(
        &self,
        query_text: &str,
        scope: Option<&str>,
        now_ts: f64,
        top_k: usize,
        half_life_days: f64,
    ) -> PyResult<String> {
        let hits = self
            .inner
            .query(query_text, scope, now_ts, top_k, half_life_days);
        serde_json::to_string(&hits).map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    #[pyo3(signature = (query_text, scope=None, now_ts=0.0, top_k=4, max_chars=200))]
    pub fn render_prompt_context(
        &self,
        query_text: &str,
        scope: Option<&str>,
        now_ts: f64,
        top_k: usize,
        max_chars: usize,
    ) -> String {
        self.inner
            .render_prompt_context(query_text, scope, now_ts, top_k, max_chars)
    }

    pub fn to_json(&self) -> PyResult<String> {
        self.inner
            .to_json()
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    #[staticmethod]
    pub fn from_json(raw: &str) -> PyResult<Self> {
        InnerHomeMemoryStore::from_json(raw)
            .map(|inner| Self { inner })
            .map_err(|e| PyValueError::new_err(format!("invalid HomeMemoryStore JSON: {e}")))
    }
}

#[pyclass(name = "HouseholdTaskEngine")]
pub struct PyHouseholdTaskEngine {
    inner: InnerHouseholdTaskEngine,
}

#[pymethods]
impl PyHouseholdTaskEngine {
    #[new]
    #[pyo3(signature = (ledger_capacity=256, echo_s=5.0, fight_s=300.0))]
    pub fn new(ledger_capacity: usize, echo_s: f64, fight_s: f64) -> Self {
        Self {
            inner: InnerHouseholdTaskEngine::new(ledger_capacity, echo_s, fight_s),
        }
    }

    pub fn upsert_task_json(&mut self, task_json: &str) -> PyResult<()> {
        let task: HouseholdTask = serde_json::from_str(task_json)
            .map_err(|e| PyValueError::new_err(format!("invalid HouseholdTask JSON: {e}")))?;
        self.inner.upsert_task(task);
        Ok(())
    }

    pub fn remove_task(&mut self, task_id: &str) -> bool {
        self.inner.remove_task(task_id)
    }

    pub fn list_tasks_json(&self) -> PyResult<String> {
        serde_json::to_string(&self.inner.list_tasks())
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    pub fn rule_phase(&self, task_id: &str, rule_id: &str) -> &'static str {
        match self.inner.rule_phase(task_id, rule_id) {
            smartcore_gemini::RulePhase::Idle => "idle",
            smartcore_gemini::RulePhase::Active => "active",
        }
    }

    #[pyo3(signature = (device, owner, now_s, lease_s=5.0))]
    pub fn try_acquire_device_slot(
        &mut self,
        device: &str,
        owner: &str,
        now_s: f64,
        lease_s: f64,
    ) -> bool {
        self.inner
            .try_acquire_device_slot(device, owner, now_s, lease_s)
    }

    pub fn release_device_slot(&mut self, device: &str, owner: &str) -> bool {
        self.inner.release_device_slot(device, owner)
    }

    pub fn evaluate_json(
        &mut self,
        state_items_json: &str,
        trigger_event_id: &str,
        now_s: f64,
    ) -> PyResult<String> {
        let items: Vec<(String, String, Value)> = serde_json::from_str(state_items_json)
            .map_err(|e| PyValueError::new_err(format!("invalid state items JSON: {e}")))?;
        let mut state: FxHashMap<(String, String), Value> =
            FxHashMap::with_capacity_and_hasher(items.len(), Default::default());
        for (d, p, v) in items {
            state.insert((d, p), v);
        }
        let fired = self.inner.evaluate(&state, trigger_event_id, now_s);
        serde_json::to_string(&fired).map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    #[pyo3(signature = (task_id, rule_id, trigger_event_id, device, target, value_json, source, ts_s, status="ok"))]
    pub fn record_action_json(
        &mut self,
        task_id: &str,
        rule_id: &str,
        trigger_event_id: &str,
        device: &str,
        target: &str,
        value_json: &str,
        source: &str,
        ts_s: f64,
        status: &str,
    ) -> PyResult<String> {
        let val: Value = serde_json::from_str(value_json).unwrap_or(Value::Null);
        let entry = self.inner.ledger.record(
            task_id,
            rule_id,
            trigger_event_id,
            device,
            target,
            val,
            source,
            ts_s,
            status,
        );
        serde_json::to_string(&entry).map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }

    #[pyo3(signature = (device, target, now_s, echo_s=5.0))]
    pub fn is_recent_echo(&self, device: &str, target: &str, now_s: f64, echo_s: f64) -> bool {
        self.inner
            .ledger
            .is_recent_echo(device, target, now_s, echo_s)
    }

    #[pyo3(signature = (device, target, value_json, rule_id, now_s, fight_s=300.0))]
    pub fn conflict_rule(
        &self,
        device: &str,
        target: &str,
        value_json: &str,
        rule_id: &str,
        now_s: f64,
        fight_s: f64,
    ) -> Option<String> {
        let val: Value = serde_json::from_str(value_json).unwrap_or(Value::Null);
        self.inner
            .ledger
            .conflict_rule(device, target, &val, rule_id, now_s, fight_s)
    }

    #[pyo3(signature = (limit=20))]
    pub fn recent_ledger_json(&self, limit: usize) -> PyResult<String> {
        serde_json::to_string(&self.inner.ledger.recent(limit))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))
    }
}

#[pyfunction]
#[pyo3(signature = (prev, curr, width, height, diff_threshold=18, min_changed_ratio=0.015, grid_cols=16, grid_rows=12, tile_ratio_threshold=0.08, pad_ratio=0.12, min_crop_fraction=0.25))]
pub fn vision_analyze_luma_diff_py<'py>(
    py: Python<'py>,
    prev: &[u8],
    curr: &[u8],
    width: u32,
    height: u32,
    diff_threshold: u8,
    min_changed_ratio: f32,
    grid_cols: u32,
    grid_rows: u32,
    tile_ratio_threshold: f32,
    pad_ratio: f32,
    min_crop_fraction: f32,
) -> PyResult<Bound<'py, PyDict>> {
    let cfg = VisionGateConfig {
        diff_threshold,
        min_changed_ratio,
        grid_cols,
        grid_rows,
        tile_ratio_threshold,
        pad_ratio,
        min_crop_fraction,
        cooldown_s: 0.0,
    };
    let dec = analyze_luma_diff(prev, curr, width, height, &cfg).map_err(PyValueError::new_err)?;
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "triggered", dec.triggered);
    dict_set!(py, d, "reason", dec.reason);
    dict_set!(py, d, "motion_score", dec.motion_score);
    dict_set!(py, d, "changed_pixels", dec.changed_pixels);
    dict_set!(py, d, "total_pixels", dec.total_pixels);
    dict_set!(py, d, "active_tiles", dec.active_tiles);
    if let Some(c) = dec.crop {
        let cd = PyDict::new_bound(py);
        dict_set!(py, cd, "x", c.x);
        dict_set!(py, cd, "y", c.y);
        dict_set!(py, cd, "width", c.width);
        dict_set!(py, cd, "height", c.height);
        dict_set!(py, cd, "norm_x", c.norm_x);
        dict_set!(py, cd, "norm_y", c.norm_y);
        dict_set!(py, cd, "norm_w", c.norm_w);
        dict_set!(py, cd, "norm_h", c.norm_h);
        d.set_item("crop", cd)?;
    } else {
        d.set_item("crop", py.None())?;
    }
    Ok(d)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<GeminiEngine>()?;
    m.add_class::<PyHomeMemoryStore>()?;
    m.add_class::<PyHouseholdTaskEngine>()?;
    m.add_function(wrap_pyfunction!(vision_analyze_luma_diff_py, m)?)?;
    Ok(())
}
