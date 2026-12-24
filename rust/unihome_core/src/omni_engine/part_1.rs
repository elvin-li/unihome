#![allow(unused_imports)]
use super::*;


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
        now_mono_ms: Option<u64>,
        now_epoch_ms: Option<u64>,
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
        now_epoch_ms: Option<u64>,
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
        max_items: usize,
        now_mono_ms: Option<u64>,
        self_ctx_ttl_ms: u64,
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
        ttl_ms: u64,
        now_mono_ms: Option<u64>,
    ) {
        let mono_ms = now_mono_ms.unwrap_or_else(monotonic_ms);
        self.inner.register_self_context(ctx_id, mono_ms, ttl_ms);
    }

    #[pyo3(signature = (ttl_ms=2500, now_mono_ms=None))]
    pub fn generate_self_context(&self, ttl_ms: u64, now_mono_ms: Option<u64>) -> String {
        let mono_ms = now_mono_ms.unwrap_or_else(monotonic_ms);
        self.inner
            .generate_and_register_self_context(mono_ms, ttl_ms)
    }

    #[pyo3(signature = (ctx_id, now_mono_ms=None))]
    pub fn check_self_context(&self, ctx_id: &str, now_mono_ms: Option<u64>) -> bool {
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

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("INGEST_NOOP", INGEST_NOOP)?;
    m.add("INGEST_PUSHED", INGEST_PUSHED)?;
    m.add("INGEST_REMOVED", INGEST_REMOVED)?;
    m.add("INGEST_NEED_META", INGEST_NEED_META)?;
    m.add("INGEST_ADMITTED_HAP", INGEST_ADMITTED_HAP)?;
    m.add("INGEST_ADMITTED_MATTER", INGEST_ADMITTED_MATTER)?;
    m.add_class::<PyCompiledEntityFilter>()?;
    m.add_class::<PyOmniStateEngine>()?;
    m.add_function(wrap_pyfunction!(curator_assign_clusters_py, m)?)?;
    m.add_function(wrap_pyfunction!(sanitize_ha_attrs_py, m)?)?;
    m.add_function(wrap_pyfunction!(classify_and_tally_device_py, m)?)?;
    Ok(())
}
