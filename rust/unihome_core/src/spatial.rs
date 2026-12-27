//! PyO3 ABI3 bindings for `spatial-core`: multi-floor floorplan & room polygon manager,
//! 2D/3D Kalman + Hungarian tracker, door-coupled stationary-hold engine, and
//! ESPHome LD2450 23-gon / `0x00C2` BLE / MIoT radial hardware zone compiler.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use serde_json::{json, Value};
use std::sync::Mutex;

use spatial_core::{
    build_ld2450_area_filter_cmd, decode_ld2450_raw_frame, parse_ld2450_xy_outcome,
    solve_radar_pose_calibration, solve_ruler_scale, FloorplanMeta, MapConfig, ParseXyOutcome,
    PlacedDevicePin, RadarNode, RawRadarPoint, RoomPolygon, SpatialEngine, ZonePolygon,
};

use crate::py_util::{dict_set, py_any_to_serde_val, serde_val_to_py, BytesLike};

#[pyclass(name = "SpatialEngine")]
pub struct SpatialEnginePy {
    inner: Mutex<SpatialEngine>,
}

impl SpatialEnginePy {
    fn lock(&self) -> std::sync::MutexGuard<'_, SpatialEngine> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner())
    }
}

#[pymethods]
impl SpatialEnginePy {
    #[new]
    pub fn new() -> Self {
        Self {
            inner: Mutex::new(SpatialEngine::new()),
        }
    }

    pub fn load_snapshot_json(&self, py: Python<'_>, json_str: &str) -> PyResult<()> {
        py.allow_threads(|| self.lock().load_snapshot_json(json_str))
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    pub fn dump_snapshot_json(&self, py: Python<'_>) -> PyResult<String> {
        py.allow_threads(|| self.lock().dump_snapshot_json())
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    #[pyo3(signature = (json_str, target_map=None))]
    pub fn import_rmm_json(
        &self,
        py: Python<'_>,
        json_str: &str,
        target_map: Option<&str>,
    ) -> PyResult<()> {
        py.allow_threads(|| self.lock().import_rmm_json(json_str, target_map))
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    pub fn stream_payload(&self, py: Python<'_>) -> PyResult<PyObject> {
        let val = py.allow_threads(|| self.lock().build_stream_payload());
        serde_val_to_py(py, &val)
    }

    #[pyo3(signature = (map_id, meta=None, config=None))]
    pub fn upsert_map(
        &self,
        py: Python<'_>,
        map_id: &str,
        meta: Option<&Bound<'_, PyAny>>,
        config: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<()> {
        let meta_val = match meta {
            Some(m) if !m.is_none() => Some(py_any_to_serde_val(m, 0)?),
            _ => None,
        };
        let cfg_val = match config {
            Some(c) if !c.is_none() => Some(py_any_to_serde_val(c, 0)?),
            _ => None,
        };
        py.allow_threads(|| -> Result<(), String> {
            let mut eng = self.lock();
            let parsed_meta = if let Some(v) = meta_val {
                let patch_obj = v
                    .as_object()
                    .ok_or_else(|| "map meta must be a JSON object/dict".to_string())?;
                let mut cur = eng.store.maps.get(map_id).map(|x| x.meta.clone()).unwrap_or_default();
                let mut cur_v = serde_json::to_value(&cur).map_err(|e| e.to_string())?;
                if let Some(co) = cur_v.as_object_mut() {
                    for (k, pv) in patch_obj {
                        co.insert(k.clone(), pv.clone());
                    }
                }
                cur = serde_json::from_value::<FloorplanMeta>(cur_v)
                    .map_err(|e| e.to_string())?;
                Some(cur)
            } else {
                None
            };
            let parsed_cfg = if let Some(v) = cfg_val {
                let patch_obj = v
                    .as_object()
                    .ok_or_else(|| "map config must be a JSON object/dict".to_string())?;
                let mut cur = eng.store.maps.get(map_id).map(|x| x.config.clone()).unwrap_or_default();
                let mut cur_v = serde_json::to_value(&cur).map_err(|e| e.to_string())?;
                if let Some(co) = cur_v.as_object_mut() {
                    for (k, pv) in patch_obj {
                        co.insert(k.clone(), pv.clone());
                    }
                }
                cur = serde_json::from_value::<MapConfig>(cur_v)
                    .map_err(|e| e.to_string())?;
                Some(cur)
            } else {
                None
            };
            eng.upsert_map(map_id, parsed_meta, parsed_cfg);
            Ok(())
        })
        .map_err(PyValueError::new_err)
    }

    pub fn delete_map(&self, py: Python<'_>, map_id: &str) -> bool {
        py.allow_threads(|| self.lock().delete_map(map_id))
    }

    pub fn upsert_radar(
        &self,
        py: Python<'_>,
        radar_name: &str,
        node_obj: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let v = py_any_to_serde_val(node_obj, 0)?;
        if !v.is_object() {
            return Err(PyValueError::new_err("radar node must be a JSON object/dict"));
        }
        py.allow_threads(|| -> Result<(), String> {
            let mut eng = self.lock();
            let merged = if let Some(existing) = eng.store.radars.get(radar_name) {
                let mut base = serde_json::to_value(existing).unwrap_or_else(|_| json!({}));
                if let (Some(bo), Some(po)) = (base.as_object_mut(), v.as_object()) {
                    for (k, pv) in po {
                        if k == "layout" {
                            if let (Some(blo), Some(plo)) = (
                                bo.entry("layout")
                                    .or_insert_with(|| json!({}))
                                    .as_object_mut(),
                                pv.as_object(),
                            ) {
                                for (lk, lv) in plo {
                                    blo.insert(lk.clone(), lv.clone());
                                }
                                continue;
                            }
                        }
                        bo.insert(k.clone(), pv.clone());
                    }
                }
                base
            } else {
                v
            };
            let node: RadarNode =
                serde_json::from_value(merged).map_err(|e| e.to_string())?;
            eng.upsert_radar(radar_name, node);
            Ok(())
        })
        .map_err(PyValueError::new_err)
    }

    pub fn remove_radar(&self, py: Python<'_>, radar_name: &str) -> bool {
        py.allow_threads(|| self.lock().remove_radar(radar_name))
    }

    pub fn set_radar_pause(&self, py: Python<'_>, radar_name: &str, paused: bool) {
        py.allow_threads(|| {
            let mut eng = self.lock();
            if let Some(r) = eng.store.radars.get_mut(radar_name) {
                r.paused = paused;
                if paused {
                    r.live_points.clear();
                }
            }
        });
    }

    pub fn set_radar_online(
        &self,
        py: Python<'_>,
        radar_name: &str,
        is_online: bool,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now_ts: f64,
    ) -> PyResult<()> {
        py.allow_threads(|| self.lock().set_radar_online(radar_name, is_online, now_ts));
        Ok(())
    }

    #[pyo3(signature = (map_id, zone_type, zones_obj, radar_name=None))]
    pub fn update_zones(
        &self,
        py: Python<'_>,
        map_id: &str,
        zone_type: &str,
        zones_obj: &Bound<'_, PyAny>,
        radar_name: Option<&str>,
    ) -> PyResult<()> {
        let v = py_any_to_serde_val(zones_obj, 0)?;
        py.allow_threads(|| -> Result<(), String> {
            let mut eng = self.lock();
            if let Some(rname) = radar_name.filter(|s| !s.is_empty()) {
                let Some(r) = eng.store.radars.get_mut(rname) else {
                    return Err(format!("unknown radar: {rname}"));
                };
                let parsed: Vec<ZonePolygon> =
                    serde_json::from_value(v).map_err(|e| e.to_string())?;
                match zone_type {
                    "monitor_zones" => r.monitor_zones = parsed,
                    "hw_detect_zones" => r.hw_detect_zones = parsed,
                    "hw_block_zones" => r.hw_block_zones = parsed,
                    "hw_stay_zones" => r.hw_stay_zones = parsed,
                    _ => return Err(format!("unknown radar zone_type: {zone_type}")),
                }
                r.rebuild_caches();
                return Ok(());
            }

            let m = eng.store.maps.entry(map_id.to_string()).or_default();
            match zone_type {
                "include_zones" => {
                    m.zones.include_zones =
                        serde_json::from_value(v).map_err(|e| e.to_string())?;
                }
                "exclude_zones" => {
                    m.zones.exclude_zones =
                        serde_json::from_value(v).map_err(|e| e.to_string())?;
                }
                "entrance_zones" => {
                    m.zones.entrance_zones =
                        serde_json::from_value(v).map_err(|e| e.to_string())?;
                }
                "stationary_zones" => {
                    m.zones.stationary_zones =
                        serde_json::from_value(v).map_err(|e| e.to_string())?;
                }
                "room_zones" => {
                    m.zones.room_zones =
                        serde_json::from_value::<Vec<RoomPolygon>>(v).map_err(|e| e.to_string())?;
                }
                "device_pins" => {
                    m.zones.device_pins = serde_json::from_value::<Vec<PlacedDevicePin>>(v)
                        .map_err(|e| e.to_string())?;
                }
                _ => return Err(format!("unknown map zone_type: {zone_type}")),
            }
            m.zones.rebuild_caches();
            Ok(())
        })
        .map_err(PyValueError::new_err)
    }

    pub fn ingest_points(
        &self,
        py: Python<'_>,
        radar_name: &str,
        points: Vec<(
            Bound<'_, PyAny>,
            Bound<'_, PyAny>,
            Bound<'_, PyAny>,
            Bound<'_, PyAny>,
            Bound<'_, PyAny>,
            bool,
        )>,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now_ts: f64,
    ) -> PyResult<()> {
        let mut pts = Vec::with_capacity(points.len());
        for (slot_ob, x_ob, y_ob, z_ob, spd_ob, is_1d) in &points {
            let slot = crate::py_util::extract_u8_strict(slot_ob)?;
            let x_mm = crate::py_util::extract_finite_f64_strict(x_ob)?;
            let y_mm = crate::py_util::extract_finite_f64_strict(y_ob)?;
            let z_mm = crate::py_util::extract_finite_f64_strict(z_ob)?;
            let speed_mps = crate::py_util::extract_finite_f64_strict(spd_ob)?;
            pts.push(RawRadarPoint {
                slot,
                x_mm,
                y_mm,
                z_mm,
                speed_mps,
                is_1d: *is_1d,
            });
        }
        py.allow_threads(|| {
            self.lock().ingest_points(radar_name, pts, now_ts);
        });
        Ok(())
    }

    pub fn ingest_udp_datagram(
        &self,
        py: Python<'_>,
        payload: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now_ts: f64,
    ) -> PyResult<String> {
        py.allow_threads(|| self.lock().ingest_udp_datagram(payload.as_slice(), now_ts))
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    pub fn ingest_ld2450_raw(
        &self,
        py: Python<'_>,
        radar_name: &str,
        buf: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now_ts: f64,
    ) -> PyResult<usize> {
        py.allow_threads(|| self.lock().ingest_ld2450_raw(radar_name, buf.as_slice(), now_ts))
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    /// Atomic ESPHome `ld2450` `xy` text sensor ingestion (`target_1_xy..target_3_xy`).
    /// Eliminates cross-frame X/Y tearing and detects `esphome#21734` `"unknown"` UART link loss.
    pub fn ingest_xy_frame(
        &self,
        py: Python<'_>,
        radar_name: &str,
        xy_texts: Vec<Option<String>>,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now_ts: f64,
    ) -> PyResult<&'static str> {
        let status = py.allow_threads(|| {
            let mut pts = Vec::with_capacity(xy_texts.len().min(u8::MAX as usize));
            let mut saw_link_lost = false;
            let mut saw_healthy = false;
            for (idx, item) in xy_texts.iter().enumerate() {
                let Ok(slot) = u8::try_from(idx + 1) else {
                    break;
                };
                let Some(ref txt) = item else { continue };
                match parse_ld2450_xy_outcome(txt, slot) {
                    ParseXyOutcome::Point(p) => {
                        saw_healthy = true;
                        pts.push(p);
                    }
                    ParseXyOutcome::Empty => {
                        saw_healthy = true;
                    }
                    ParseXyOutcome::LinkLost => {
                        saw_link_lost = true;
                    }
                }
            }
            let mut eng = self.lock();
            if saw_link_lost && !saw_healthy && pts.is_empty() {
                eng.set_radar_online(radar_name, false, now_ts);
                return "link_lost";
            }
            eng.ingest_points(radar_name, pts, now_ts);
            "ok"
        });
        Ok(status)
    }

    #[pyo3(signature = (radar_name, zones_mask, occupied, now_ts, distance_m=None))]
    pub fn ingest_1d_sector(
        &self,
        py: Python<'_>,
        radar_name: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] zones_mask: u8,
        occupied: bool,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now_ts: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_finite_f64_strict")] distance_m: Option<f64>,
    ) -> PyResult<()> {
        py.allow_threads(|| {
            self.lock()
                .ingest_1d_sector(radar_name, zones_mask, distance_m, occupied, now_ts);
        });
        Ok(())
    }

    pub fn notify_door_event(
        &self,
        py: Python<'_>,
        door_id: &str,
        area_id: &str,
        is_open: bool,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now_ts: f64,
    ) -> PyResult<()> {
        py.allow_threads(|| {
            self.lock()
                .notify_door_event(door_id, area_id, is_open, now_ts);
        });
        Ok(())
    }

    pub fn reset_history(&self, py: Python<'_>) {
        py.allow_threads(|| self.lock().reset_history());
    }

    pub fn compile_hardware_zones(&self, py: Python<'_>, radar_name: &str) -> PyResult<PyObject> {
        let val_opt = py
            .allow_threads(|| -> Result<Option<Value>, String> {
                let Some(comp) = self.lock().compile_hardware_zones(radar_name) else {
                    return Ok(None);
                };
                let mut val = serde_json::to_value(&comp).map_err(|e| e.to_string())?;
                let (mode, src_rects) = if !comp.block_rects.is_empty() {
                    (2u16, &comp.block_rects)
                } else if !comp.detect_rects.is_empty() {
                    (1u16, &comp.detect_rects)
                } else {
                    (0u16, &comp.detect_rects)
                };
                let raw_rects: Vec<[i16; 4]> = src_rects
                    .iter()
                    .take(3)
                    .map(|r| {
                        let clamp_i16 = |v: i32| v.clamp(i16::MIN as i32, i16::MAX as i32) as i16;
                        [
                            clamp_i16(r.x1_mm),
                            clamp_i16(r.y1_mm),
                            clamp_i16(r.x2_mm),
                            clamp_i16(r.y2_mm),
                        ]
                    })
                    .collect();
                let cmd_bytes = build_ld2450_area_filter_cmd(mode, &raw_rects);
                let hex_cmd: String = cmd_bytes.iter().map(|b| format!("{b:02x}")).collect();
                if let Some(obj) = val.as_object_mut() {
                    obj.insert("ble_00c2_hex".to_string(), Value::String(hex_cmd));
                    obj.insert("ble_00c2_mode".to_string(), json!(mode));
                }
                Ok(Some(val))
            })
            .map_err(PyValueError::new_err)?;
        match val_opt {
            Some(val) => serde_val_to_py(py, &val),
            None => Ok(py.None()),
        }
    }

    #[pyo3(signature = (x1, y1, x2, y2, real_meters, aspect_ratio=None))]
    pub fn solve_ruler_scale(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] x1: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] y1: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] x2: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] y2: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] real_meters: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_finite_f64_strict")] aspect_ratio: Option<f64>,
    ) -> Option<f64> {
        let ar = aspect_ratio.filter(|v| v.is_finite() && *v > 0.05).unwrap_or(1.0);
        solve_ruler_scale(x1, y1 / ar, x2, y2 / ar, real_meters)
    }

    #[pyo3(signature = (pairs, radar_name=None, lock_origin=false))]
    pub fn solve_radar_calibration(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_array4_vec")] pairs: Vec<[f64; 4]>,
        radar_name: Option<&str>,
        lock_origin: bool,
    ) -> PyResult<PyObject> {
        let val_opt = py
            .allow_threads(|| -> Result<Option<Value>, String> {
                let current = {
                    let eng = self.lock();
                    radar_name
                        .and_then(|n| eng.store.radars.get(n))
                        .map(|r| r.layout.clone())
                        .unwrap_or_default()
                };
                let Some(res) = solve_radar_pose_calibration(&pairs, &current, lock_origin) else {
                    return Ok(None);
                };
                serde_json::to_value(&res)
                    .map(Some)
                    .map_err(|e| e.to_string())
            })
            .map_err(PyValueError::new_err)?;
        match val_opt {
            Some(val) => serde_val_to_py(py, &val),
            None => Ok(py.None()),
        }
    }

    pub fn tick(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now_ts: f64,
    ) -> PyResult<PyObject> {
        let val = py
            .allow_threads(|| {
                let rep = self.lock().tick(now_ts);
                serde_json::to_value(&rep).map_err(|e| e.to_string())
            })
            .map_err(PyValueError::new_err)?;
        serde_val_to_py(py, &val)
    }
}

#[pyfunction]
fn spatial_decode_ld2450_raw_py<'py>(
    py: Python<'py>,
    buf: BytesLike,
) -> PyResult<Bound<'py, PyList>> {
    let pts = decode_ld2450_raw_frame(buf.as_slice())
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    let out = PyList::empty_bound(py);
    for p in pts {
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "slot", p.slot);
        dict_set!(py, d, "x_mm", p.x_mm);
        dict_set!(py, d, "y_mm", p.y_mm);
        dict_set!(py, d, "speed_mps", p.speed_mps);
        out.append(d)?;
    }
    Ok(out)
}

#[pyfunction]
fn spatial_build_ld2450_area_cmd_py<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] mode: u16,
    #[pyo3(from_py_with = "crate::py_util::extract_i16_array4_vec")] rects: Vec<[i16; 4]>,
) -> Bound<'py, PyBytes> {
    let bytes = build_ld2450_area_filter_cmd(mode, &rects);
    PyBytes::new_bound(py, &bytes)
}

#[pyfunction]
#[pyo3(signature = (b64_payload, max_json_bytes = spatial_core::DEFAULT_MAX_VACUUM_MAP_JSON_BYTES))]
fn decode_vacuum_map_py(
    py: Python<'_>,
    b64_payload: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_json_bytes: usize,
) -> PyResult<PyObject> {
    let val = py
        .allow_threads(|| {
            spatial_core::decode_vacuum_map_snapshot(b64_payload.as_slice(), max_json_bytes)
        })
        .map_err(|e| PyValueError::new_err(e.message()))?;
    serde_val_to_py(py, &val)
}

#[pyfunction]
fn parse_image_dimensions_py(py: Python<'_>, raw: BytesLike) -> Option<(u32, u32, &'static str)> {
    crate::py_util::maybe_allow_threads!(
        py,
        raw.len(),
        spatial_core::parse_image_dimensions(raw.as_slice())
    )
}

#[pyfunction]
fn parse_image_dimensions_and_sha256_py(
    py: Python<'_>,
    raw: BytesLike,
) -> Option<(u32, u32, &'static str, String)> {
    crate::py_util::maybe_allow_threads!(
        py,
        raw.len(),
        spatial_core::parse_image_dimensions_and_sha256(raw.as_slice())
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<SpatialEnginePy>()?;
    m.add_function(wrap_pyfunction!(spatial_decode_ld2450_raw_py, m)?)?;
    m.add_function(wrap_pyfunction!(spatial_build_ld2450_area_cmd_py, m)?)?;
    m.add_function(wrap_pyfunction!(decode_vacuum_map_py, m)?)?;
    m.add_function(wrap_pyfunction!(parse_image_dimensions_py, m)?)?;
    m.add_function(wrap_pyfunction!(parse_image_dimensions_and_sha256_py, m)?)?;
    Ok(())
}
