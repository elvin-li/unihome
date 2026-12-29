use catalog_engine::CatalogBuilder;
use flate2::read::GzDecoder;
use serde_json::{Map, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};

fn read_json_auto(path: &Path) -> Value {
    let raw = fs::read(path).unwrap_or_else(|e| panic!("failed to read {}: {e}", path.display()));
    if path.extension().and_then(|s| s.to_str()) == Some("gz") {
        let mut dec = GzDecoder::new(&raw[..]);
        let mut out = Vec::new();
        dec.read_to_end(&mut out)
            .unwrap_or_else(|e| panic!("failed to gunzip {}: {e}", path.display()));
        serde_json::from_slice(&out)
            .unwrap_or_else(|e| panic!("invalid JSON in {}: {e}", path.display()))
    } else {
        serde_json::from_slice(&raw)
            .unwrap_or_else(|e| panic!("invalid JSON in {}: {e}", path.display()))
    }
}

fn has_glob(pat: &str) -> bool {
    pat.contains('*') || pat.contains('?') || pat.contains('[')
}

fn is_model_token(val: &str) -> bool {
    val.contains('.') && !val.contains(' ') && !val.contains('/') && !val.starts_with('.')
}

fn model_key_str(v: &Value) -> Option<String> {
    if let Some(s) = v.as_str() {
        Some(s.to_string())
    } else if let Some(i) = v.as_i64() {
        Some(i.to_string())
    } else {
        v.as_u64().map(|u| u.to_string())
    }
}

fn supplemental_xg3_entries() -> Vec<Value> {
    serde_json::json!([
        {
            "section": "ble",
            "upstream": [8179],
            "models": [
                {
                    "model": 8179,
                    "kind": "ble",
                    "brand": "Xiaomi",
                    "name": "Toothbrush T501",
                    "market": "MES608",
                    "alias": ["xiaomi.toothbrush.t501", "soocare.toothbrush.t501"],
                },
            ],
            "spec": [
                {"conv": "BaseConv", "attr": "action", "domain": "sensor", "mi": null},
                {"conv": "BLEByteConv", "attr": "battery", "domain": "sensor", "mi": 4106},
                {"conv": "BLEByteConv", "attr": "supply", "domain": "sensor", "mi": 4115},
                {"conv": "BLEToothbrush", "attr": "toothbrush", "domain": null, "mi": 16},
                {"conv": "BLEToothbrush", "attr": "toothbrush", "domain": null, "mi": 12291},
            ],
        },
        {
            "section": "ble",
            "upstream": [23985],
            "models": [
                {
                    "model": 23985,
                    "kind": "ble",
                    "brand": "Vchon",
                    "name": "MBS-17",
                    "market": "MBS-17",
                    "alias": ["vchon.sensor_ht.mbs17"],
                },
            ],
            "spec": [
                {"conv": "BLEMathConv", "attr": "temperature", "domain": "sensor", "mi": 4100,
                 "params": {"multiply": 0.1, "round": 1, "signed": true}},
                {"conv": "BLEMathConv", "attr": "humidity", "domain": "sensor", "mi": 4102,
                 "params": {"multiply": 0.1}},
                {"conv": "BLEByteConv", "attr": "battery", "domain": "sensor", "mi": 4106},
                {"conv": "BLETempHumi", "attr": "th", "domain": null, "mi": 4109},
            ],
        },
        {
            "section": "ble",
            "upstream": [15599],
            "models": [
                {
                    "model": "yeeloc.etool.m09",
                    "kind": "ble",
                    "brand": "Yeelock",
                    "name": "Drawer Cabinet Switch Pro",
                    "market": "yeeloc.etool.m09",
                    "alias": [],
                },
            ],
            "spec": [
                {"conv": "BaseConv", "attr": "action", "domain": "sensor", "mi": null, "entity": {"enabled": false}},
                {"conv": "BLELock", "attr": "lock", "domain": null, "mi": 11},
                {"conv": "BLEByteConv", "attr": "battery", "domain": "sensor", "mi": 4106},
                {"conv": "BLEMapConv", "attr": "lock", "domain": "binary_sensor", "mi": 4110,
                 "params": {"map": {"00": true, "01": false}}},
            ],
        },
        {
            "section": "mesh",
            "upstream": [28245],
            "models": [
                {
                    "model": "xiaomi.switch.w2b",
                    "kind": "mesh",
                    "brand": "Xiaomi",
                    "name": "Xiaomi Smart Wall Switch 2B (2 Gang)",
                    "market": "xiaomi.switch.w2b",
                    "alias": ["28245", "XMS01BXS"],
                },
            ],
            "spec": [
                {"conv": "BaseConv", "attr": "channel_1", "domain": "switch", "mi": "2.p.1"},
                {"conv": "BaseConv", "attr": "channel_2", "domain": "switch", "mi": "3.p.1"},
                {"conv": "BaseConv", "attr": "action", "domain": "sensor", "mi": null, "entity": {"enabled": false}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "4.e.1", "params": {"value": "button_1_single"}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "4.e.2", "params": {"value": "button_1_double"}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "4.e.3", "params": {"value": "button_1_hold"}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "5.e.1", "params": {"value": "button_2_single"}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "5.e.2", "params": {"value": "button_2_double"}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "5.e.3", "params": {"value": "button_2_hold"}},
                {"conv": "MapConv", "attr": "switch_mode_1", "domain": "select", "mi": "2.p.2", "params": {"map": {"$map": [[0, "Wired And Wireless"], [1, "Wireless"]]}}},
                {"conv": "MapConv", "attr": "switch_mode_2", "domain": "select", "mi": "3.p.2", "params": {"map": {"$map": [[0, "Wired And Wireless"], [1, "Wireless"]]}}},
                {"conv": "BaseConv", "attr": "led", "domain": "switch", "mi": "7.p.1"},
            ],
        },
        {
            "section": "mesh",
            "upstream": [21608],
            "models": [
                {
                    "model": "xiaomi.switch.w3",
                    "kind": "mesh",
                    "brand": "Xiaomi",
                    "name": "Xiaomi Smart Wall Switch (3 Gang)",
                    "market": "xiaomi.switch.w3",
                    "alias": ["21608", "XMS01CXS"],
                },
            ],
            "spec": [
                {"conv": "BaseConv", "attr": "channel_1", "domain": "switch", "mi": "2.p.1"},
                {"conv": "BaseConv", "attr": "channel_2", "domain": "switch", "mi": "3.p.1"},
                {"conv": "BaseConv", "attr": "channel_3", "domain": "switch", "mi": "4.p.1"},
                {"conv": "BaseConv", "attr": "action", "domain": "sensor", "mi": null, "entity": {"enabled": false}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "5.e.1", "params": {"value": "button_1_single"}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "5.e.2", "params": {"value": "button_1_double"}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "5.e.3", "params": {"value": "button_1_hold"}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "6.e.1", "params": {"value": "button_2_single"}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "6.e.2", "params": {"value": "button_2_double"}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "6.e.3", "params": {"value": "button_2_hold"}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "7.e.1", "params": {"value": "button_3_single"}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "7.e.2", "params": {"value": "button_3_double"}},
                {"conv": "ConstConv", "attr": "action", "domain": null, "mi": "7.e.3", "params": {"value": "button_3_hold"}},
                {"conv": "BaseConv", "attr": "led", "domain": "switch", "mi": "9.p.1"},
            ],
        },
        {
            "section": "zigbee_3rd",
            "models": [
                {
                    "model": "VINDSTYRKA",
                    "kind": "zigbee",
                    "brand": "IKEA",
                    "name": "VINDSTYRKA air quality sensor",
                    "market": "E2112",
                    "alias": ["ikea.airmonitor.e2112", "E2112", "VINDSTYRKA air quality sensor"],
                },
            ],
            "spec": [
                {"conv": "MathConv", "attr": "temperature", "domain": "sensor", "mi": "0.1.85", "params": {"round": 1}},
                {"conv": "MathConv", "attr": "humidity", "domain": "sensor", "mi": "0.2.85", "params": {"round": 1}},
                {"conv": "MathConv", "attr": "pm25", "domain": "sensor", "mi": "0.3.85", "params": {"min": 0, "max": 1000, "round": 0}},
                {"conv": "MathConv", "attr": "voc_index", "domain": "sensor", "mi": "0.4.85", "params": {"min": 0, "max": 500, "round": 0}},
            ],
        },
        {
            "section": "mesh",
            "upstream": [30198],
            "models": [
                {
                    "model": 30198,
                    "kind": "mesh",
                    "brand": "Dooya",
                    "name": "Smart Curtain Controller C3",
                    "market": "dooya.motor.1545mc",
                    "alias": ["dooya.motor.1545mc"],
                },
            ],
            "spec": [
                {"conv": "MapConv", "attr": "curtain", "domain": "cover", "mi": "2.p.1",
                 "params": {"map": {"$map": [[1, "open"], [2, "close"], [3, "stop"]]}},
                 "entity": {"class": "shade"}},
            ],
        },
        {
            "section": "zigbee_3rd",
            "upstream": ["TRADFRI SHORTCUT Button"],
            "models": [
                {
                    "model": "TRADFRI SHORTCUT Button",
                    "kind": "zigbee",
                    "brand": "IKEA",
                    "name": "TRADFRI shortcut button",
                    "market": "E1812",
                    "alias": ["TRADFRI shortcut button", "ikea.remote.e1812", "E1812"],
                },
            ],
            "spec": [
                {"conv": "ButtonConv", "attr": "button", "domain": null, "mi": "13.1.85"},
                {"conv": "BatVoltConv", "attr": "battery", "domain": "sensor", "mi": "8.0.2008"},
            ],
        },
        {
            "section": "mesh",
            "models": [
                {
                    "model": "zywjw.sensor_occupy.c01",
                    "kind": "mesh",
                    "brand": "Xiaomi",
                    "name": "执梦人体存在传感器",
                    "market": "zywjw.sensor_occupy.c01",
                    "alias": [],
                },
            ],
            "spec": [
                {"conv": "BoolConv", "attr": "occupancy", "domain": "binary_sensor", "mi": "2.p.1"},
                {"conv": "BaseConv", "attr": "illuminance", "domain": "sensor", "mi": "2.p.5"},
                {"conv": "MathConv", "attr": "has_someone_duration", "domain": "sensor", "mi": "2.p.7", "entity": {"category": "diagnostic", "units": "min"}},
                {"conv": "MathConv", "attr": "no_one_duration", "domain": "sensor", "mi": "2.p.8", "entity": {"category": "diagnostic", "units": "min"}},
                {"conv": "MathConv", "attr": "occupancy_timeout", "domain": "number", "mi": "2.p.2", "params": {"min": 5, "max": 1500}, "entity": {"category": "config", "units": "s"}},
                {"conv": "MathConv", "attr": "has_someone_confirm", "domain": "number", "mi": "2.p.6", "params": {"min": 0, "max": 10000}, "entity": {"category": "config"}},
                {"conv": "MathConv", "attr": "sensitivity", "domain": "number", "mi": "3.p.10", "params": {"min": 1, "max": 9}, "entity": {"category": "config"}},
                {"conv": "MathConv", "attr": "max_distance", "domain": "number", "mi": "3.p.11", "params": {"min": 1, "max": 10}, "entity": {"category": "config", "units": "m"}},
                {"conv": "MathConv", "attr": "min_distance", "domain": "number", "mi": "3.p.13", "params": {"min": 0, "max": 900}, "entity": {"category": "config"}},
                {"conv": "BaseConv", "attr": "led", "domain": "switch", "mi": "6.p.1", "entity": {"category": "config"}},
            ],
        },
    ])
    .as_array()
    .unwrap()
    .clone()
}

/// UniHome entries win over the base catalog for the model keys in their `upstream` list.
/// Mirrors `_absorb_upstream` in `unihome/transports/gateway_root/converters/catalog.py`.
fn absorb_upstream(devices: Vec<Value>, convs: &[Value], extra: &mut [Value]) -> Vec<Value> {
    let mut claims: BTreeMap<String, usize> = BTreeMap::new();
    for (i, e) in extra.iter().enumerate() {
        for k in e.get("upstream").and_then(|v| v.as_array()).into_iter().flatten() {
            claims.insert(k.to_string(), i);
        }
    }
    let mut out = Vec::with_capacity(devices.len());
    for raw in devices {
        let Some(arr) = raw.as_array() else {
            out.push(raw);
            continue;
        };
        let mrows: Vec<Value> = arr.get(1).and_then(|v| v.as_array()).cloned().unwrap_or_default();
        let moved: Vec<usize> = (0..mrows.len())
            .filter(|&j| mrows[j].get(0).is_some_and(|k| claims.contains_key(&k.to_string())))
            .collect();
        if moved.is_empty() {
            out.push(raw);
            continue;
        }
        let crows: Vec<Value> = arr
            .get(2)
            .and_then(|v| v.as_array())
            .into_iter()
            .flatten()
            .filter_map(|cid| cid.as_u64().and_then(|c| convs.get(c as usize)).cloned())
            .collect();
        for &j in &moved {
            let m = &mrows[j];
            let at = |i: usize| m.get(i).cloned().unwrap_or(Value::Null);
            let sup = extra[claims[&at(0).to_string()]].as_object_mut().unwrap();
            let models = sup.get_mut("models").and_then(|v| v.as_array_mut()).unwrap();
            let up_alias: Vec<Value> = at(5).as_array().cloned().unwrap_or_default();
            if let Some(mine) = models.iter_mut().find(|x| x.get("model") == Some(&at(0))) {
                let al = mine.get_mut("alias").and_then(|v| v.as_array_mut()).unwrap();
                let have: BTreeSet<String> =
                    al.iter().filter_map(|a| a.as_str()).map(|a| a.to_lowercase()).collect();
                for a in up_alias {
                    if a.as_str().is_some_and(|s| !have.contains(&s.to_lowercase())) {
                        al.push(a);
                    }
                }
            } else {
                let kind = if at(1).is_null() { Value::String(String::new()) } else { at(1) };
                models.push(serde_json::json!({"model": at(0), "kind": kind, "brand": at(2),
                    "name": at(3), "market": at(4), "alias": up_alias}));
            }
            let spec = sup.get_mut("spec").and_then(|v| v.as_array_mut()).unwrap();
            let mut mis: BTreeSet<String> = spec
                .iter()
                .filter_map(|c| c.get("mi").filter(|v| !v.is_null()).map(|v| v.to_string()))
                .collect();
            let mut attrs: BTreeSet<String> =
                spec.iter().map(|c| c.get("attr").and_then(|v| v.as_str()).unwrap_or("").to_string()).collect();
            for row in &crows {
                let cell = |i: usize| row.get(i).cloned().unwrap_or(Value::Null);
                let (mi, attr) = (cell(3), cell(1).as_str().unwrap_or("").to_string());
                if (mi.is_null() && attrs.contains(&attr)) || (!mi.is_null() && mis.contains(&mi.to_string())) {
                    continue;
                }
                let or_empty = |v: Value| if v.is_null() { Value::Object(Map::new()) } else { v };
                spec.push(serde_json::json!({"conv": cell(0), "attr": attr, "domain": cell(2), "mi": mi,
                    "params": or_empty(cell(4)), "entity": or_empty(cell(5))}));
                attrs.insert(attr);
                if !mi.is_null() {
                    mis.insert(mi.to_string());
                }
            }
        }
        let keep: Vec<Value> =
            mrows.iter().enumerate().filter(|(j, _)| !moved.contains(j)).map(|(_, m)| m.clone()).collect();
        if keep.is_empty() {
            continue;
        }
        let mut entry = arr.clone();
        entry[1] = Value::Array(keep);
        out.push(Value::Array(entry));
    }
    out
}

fn index_xg3_catalog(builder: &mut CatalogBuilder, xg3_path: &Path) -> (usize, usize) {
    let doc = read_json_auto(xg3_path);
    if let Some(meta) = doc.get("meta") {
        builder.insert_json("__meta__:xg3_meta", meta).unwrap();
    }
    let is_v2 = doc.get("v").and_then(|v| v.as_i64()) == Some(2) && doc.get("convs").is_some_and(|v| v.is_array());
    let empty_convs = Vec::new();
    let conv_pool = doc.get("convs").and_then(|v| v.as_array()).unwrap_or(&empty_convs);

    let mut extra = supplemental_xg3_entries();
    let base = doc.get("devices").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    let mut entries: Vec<Value> = absorb_upstream(base, conv_pool, &mut extra);
    entries.extend(extra);

    let mut by_int: BTreeMap<String, (usize, usize)> = BTreeMap::new();
    let mut by_exact_str: BTreeMap<String, (usize, usize)> = BTreeMap::new();
    let mut by_low: BTreeMap<String, (usize, usize)> = BTreeMap::new();
    let mut defaults: BTreeMap<String, usize> = BTreeMap::new();
    let mut models_by_kind: BTreeMap<String, Vec<Value>> = BTreeMap::new();
    let mut all_models_rows: Vec<Value> = Vec::new();
    let mut prof_count = 0usize;

    for raw in entries {
        let (section, models_rows, mut spec_rows, ext_obj): (String, Vec<Value>, Vec<Vec<Value>>, Map<String, Value>) =
            if let Some(arr) = raw.as_array() {
                let sec = arr.first().and_then(|v| v.as_str()).unwrap_or("").to_string();
                let mrows = arr.get(1).and_then(|v| v.as_array()).cloned().unwrap_or_default();
                let cids = arr.get(2).and_then(|v| v.as_array()).cloned().unwrap_or_default();
                let ext = arr.get(3).and_then(|v| v.as_object()).cloned().unwrap_or_default();
                let mut specs = Vec::with_capacity(cids.len());
                if is_v2 {
                    for cid_v in cids {
                        if let Some(cid) = cid_v.as_u64() {
                            if let Some(crow) = conv_pool.get(cid as usize).and_then(|v| v.as_array()) {
                                specs.push(crow.clone());
                            }
                        }
                    }
                }
                (sec, mrows, specs, ext)
            } else if let Some(obj) = raw.as_object() {
                let sec = obj.get("section").and_then(|v| v.as_str()).unwrap_or("").to_string();
                let mut mrows = Vec::new();
                for m in obj.get("models").and_then(|v| v.as_array()).into_iter().flatten() {
                    let Some(mobj) = m.as_object() else { continue };
                    let mut row = vec![
                        mobj.get("model").cloned().unwrap_or(Value::Null),
                        Value::String(mobj.get("kind").and_then(|v| v.as_str()).unwrap_or("").to_string()),
                        mobj.get("brand").cloned().unwrap_or(Value::Null),
                        mobj.get("name").cloned().unwrap_or(Value::Null),
                        mobj.get("market").cloned().unwrap_or(Value::Null),
                        mobj.get("alias").cloned().unwrap_or_else(|| Value::Array(vec![])),
                    ];
                    while row.len() > 2 && (row.last() == Some(&Value::Null) || row.last() == Some(&Value::Array(vec![]))) {
                        row.pop();
                    }
                    mrows.push(Value::Array(row));
                }
                let mut specs = Vec::new();
                for c in obj.get("spec").and_then(|v| v.as_array()).into_iter().flatten() {
                    let Some(cobj) = c.as_object() else { continue };
                    let mut row = vec![
                        cobj.get("conv").cloned().unwrap_or_else(|| Value::String(String::new())),
                        cobj.get("attr").cloned().unwrap_or_else(|| Value::String(String::new())),
                        cobj.get("domain").cloned().unwrap_or(Value::Null),
                        cobj.get("mi").cloned().unwrap_or(Value::Null),
                        cobj.get("params").cloned().unwrap_or_else(|| Value::Object(Map::new())),
                        cobj.get("entity").cloned().unwrap_or_else(|| Value::Object(Map::new())),
                    ];
                    while row.len() > 4 && row.last() == Some(&Value::Object(Map::new())) {
                        row.pop();
                    }
                    specs.push(row);
                }
                let mut ext = Map::new();
                for k in ["ttl", "support", "default"] {
                    if let Some(v) = obj.get(k) {
                        if !v.is_null() {
                            ext.insert(k.to_string(), v.clone());
                        }
                    }
                }
                (sec, mrows, specs, ext)
            } else {
                continue;
            };

        // Backfill missing MIoT addresses on Aqara Door/Window Sensor P1 when ZCL entries lack them.
        let has_ac01 = models_rows
            .iter()
            .any(|m| m.as_array().and_then(|a| a.first()).and_then(|v| v.as_str()) == Some("lumi.magnet.ac01"));
        if has_ac01 {
            for crow in &mut spec_rows {
                let cname = crow.first().and_then(|v| v.as_str()).unwrap_or("");
                let attr = crow.get(1).and_then(|v| v.as_str()).unwrap_or("");
                let mi_is_null = crow.get(3).is_none_or(|v| v.is_null());
                if mi_is_null && cname == "ZIASZoneConv" && attr == "contact" {
                    let ent = crow.get(5).cloned().unwrap_or_else(|| Value::Object(Map::new()));
                    *crow = vec![
                        Value::String("MapConv".into()),
                        Value::String("contact".into()),
                        Value::String("binary_sensor".into()),
                        Value::String("2.p.1".into()),
                        serde_json::json!({"map": {"$map": [[0, true], [1, false]]}}),
                        ent,
                    ];
                } else if mi_is_null && cname == "ZLumiMagnetBatteryConv" && attr == "battery" {
                    let params = crow.get(4).cloned().unwrap_or_else(|| Value::Object(Map::new()));
                    let ent = crow.get(5).cloned().unwrap_or_else(|| Value::Object(Map::new()));
                    *crow = vec![
                        Value::String("BatVoltConv".into()),
                        Value::String("battery".into()),
                        Value::String("sensor".into()),
                        Value::String("3.p.2".into()),
                        params,
                        ent,
                    ];
                }
            }
        }

        let prof_idx = prof_count;
        prof_count += 1;

        if let Some(def_kind) = ext_obj.get("default").and_then(|v| v.as_str()) {
            if !def_kind.is_empty() {
                defaults.entry(def_kind.to_string()).or_insert(prof_idx);
            }
        }

        let conv_vals: Vec<Value> = spec_rows.into_iter().map(Value::Array).collect();
        let prof_doc = if ext_obj.is_empty() {
            serde_json::json!([section, models_rows, conv_vals])
        } else {
            serde_json::json!([section, models_rows, conv_vals, ext_obj])
        };
        builder.insert_json(format!("xg3_prof:{prof_idx}"), &prof_doc).unwrap();

        for (model_idx, mval) in models_rows.iter().enumerate() {
            let Some(marr) = mval.as_array() else { continue };
            let Some(model_v) = marr.first() else { continue };
            let kind_str = marr.get(1).and_then(|v| v.as_str()).unwrap_or("");
            let market_str = marr.get(4).and_then(|v| v.as_str());
            let aliases = marr.get(5).and_then(|v| v.as_array());

            let pair = (prof_idx, model_idx);
            let mut is_new_model = false;
            if let Some(ms) = model_v.as_str() {
                if !by_exact_str.contains_key(ms) {
                    by_exact_str.insert(ms.to_string(), pair);
                    is_new_model = true;
                }
                by_low.entry(ms.to_ascii_lowercase()).or_insert(pair);
            } else if let Some(mk) = model_key_str(model_v) {
                if let std::collections::btree_map::Entry::Vacant(e) = by_int.entry(mk) {
                    e.insert(pair);
                    is_new_model = true;
                }
            }
            if is_new_model {
                let row = serde_json::json!([prof_idx, model_idx, marr]);
                models_by_kind.entry(kind_str.to_string()).or_default().push(row.clone());
                all_models_rows.push(row);
            }
            if let Some(al) = aliases {
                for a in al {
                    if let Some(astr) = a.as_str() {
                        by_low.entry(astr.to_ascii_lowercase()).or_insert(pair);
                    }
                }
            }
            if let Some(mkt) = market_str {
                if is_model_token(mkt) {
                    by_low.entry(mkt.to_ascii_lowercase()).or_insert(pair);
                }
            }
            if model_v.as_str() == Some("lumi.magnet.ac01") {
                for extra_a in ["MCCGQ13LM", "lumi.magnet.agl02", "lumi.magnet.ac02"] {
                    by_low.entry(extra_a.to_ascii_lowercase()).or_insert(pair);
                }
            }
        }
    }

    for (k, (pidx, midx)) in &by_int {
        builder.insert_json(format!("xg3_int:{k}"), &serde_json::json!([pidx, midx])).unwrap();
    }
    for (lk, (pidx, midx)) in &by_low {
        builder.insert_json(format!("xg3_low:{lk}"), &serde_json::json!([pidx, midx])).unwrap();
    }
    for (ms, &(pidx, midx)) in &by_exact_str {
        let low = ms.to_ascii_lowercase();
        if by_low.get(&low).copied() != Some((pidx, midx)) {
            builder.insert_json(format!("xg3_exact:{ms}"), &serde_json::json!([pidx, midx])).unwrap();
        }
    }
    for (kind, pidx) in &defaults {
        builder.insert_json(format!("xg3_default:{kind}"), &serde_json::json!(pidx)).unwrap();
    }
    for (kind, rows) in &models_by_kind {
        builder.insert_json(format!("xg3_models:{kind}"), &Value::Array(rows.clone())).unwrap();
    }
    builder.insert_json("__meta__:xg3_models", &Value::Array(all_models_rows.clone())).unwrap();
    builder.insert_json("__meta__:xg3_count", &serde_json::json!(all_models_rows.len())).unwrap();
    (prof_count, all_models_rows.len())
}

fn main() {
    let manifest_dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
    let repo_root = manifest_dir.parent().unwrap().parent().unwrap();
    let data_dir = repo_root.join("unihome/core/customizes/data");
    let xg3_path = repo_root.join("unihome/transports/gateway_root/converters/data/xg3_devices.json.gz");
    let sources = [
        data_dir.join("miot_models.json.gz"),
        data_dir.join("miot_customizes.json"),
        data_dir.join("miio2miot.json"),
        data_dir.join("spec_patches.json"),
        data_dir.join("product_names.json.gz"),
    ];
    for p in &sources {
        println!("cargo:rerun-if-changed={}", p.display());
    }
    println!("cargo:rerun-if-changed={}", xg3_path.display());

    let mut builder = CatalogBuilder::new();
    let mut urn_count = 0usize;
    let mut miio_count = 0usize;
    let mut patch_count = 0usize;
    let mut pname_count = 0usize;
    let mut cust_model_count = 0usize;
    let mut cust_ent_count = 0usize;

    // 1. miot_models.json.gz -> urn:<model>
    let miot_doc = read_json_auto(&sources[0]);
    let mut urn_models: BTreeMap<String, String> = BTreeMap::new();
    if let Some(m) = miot_doc.get("models").and_then(|v| v.as_object()) {
        for (model, val) in m {
            if let Some(s) = val.as_str() {
                urn_models.insert(model.clone(), s.to_string());
            }
        }
    }
    let pfx = miot_doc
        .get("p")
        .and_then(|v| v.as_str())
        .unwrap_or("urn:miot-spec-v2:device:");
    if let Some(tmap) = miot_doc.get("t").and_then(|v| v.as_object()) {
        for (dt, bucket) in tmap {
            let Some(bmap) = bucket.as_object() else { continue };
            for (model, val) in bmap {
                let Some(vstr) = val.as_str() else { continue };
                let urn = if let Some(rest) = vstr.strip_prefix('@') {
                    format!("{pfx}{dt}:{rest}")
                } else {
                    let parts: Vec<&str> = model.split('.').collect();
                    let stem = if parts.len() >= 2 {
                        format!("{}-{}", parts[0], parts[parts.len() - 1])
                    } else {
                        model.clone()
                    };
                    format!("{pfx}{dt}:{stem}:{vstr}")
                };
                urn_models.insert(model.clone(), urn);
            }
        }
    }
    if let Some(omap) = miot_doc.get("o").and_then(|v| v.as_object()) {
        for (model, val) in omap {
            if let Some(s) = val.as_str() {
                urn_models.insert(model.clone(), s.to_string());
            }
        }
    }
    for (model, urn) in &urn_models {
        builder.insert_bytes(format!("urn:{model}"), urn.as_bytes());
        urn_count += 1;
    }
    if let Some(meta) = miot_doc.get("meta") {
        builder.insert_json("__meta__:miot_models_meta", meta).unwrap();
    }
    builder.insert_json("__meta__:miot_models_count", &urn_count).unwrap();

    // 2. miot_customizes.json -> cust_model:<exact>, cust_ent:<exact>, __meta__:cust_globs
    let cust_doc = read_json_auto(&sources[1]);
    let mut exact_models: BTreeMap<String, Vec<(String, Value)>> = BTreeMap::new();
    let mut exact_entities: BTreeMap<String, Vec<(String, Value)>> = BTreeMap::new();
    let mut glob_models: Map<String, Value> = Map::new();
    let mut glob_entities: Map<String, Value> = Map::new();
    let mut known_cust_models: BTreeSet<String> = BTreeSet::new();

    let cust_models_raw = cust_doc.get("models").and_then(|v| v.as_object());
    let cust_entities_raw = cust_doc.get("entities").and_then(|v| v.as_object());
    let cust_model_total = cust_models_raw.map_or(0, |m| m.len());
    let cust_ent_total = cust_entities_raw.map_or(0, |m| m.len());

    if let Some(models) = cust_models_raw {
        for (k, v) in models {
            if has_glob(k) {
                glob_models.insert(k.clone(), v.clone());
            } else {
                known_cust_models.insert(k.clone());
                exact_models
                    .entry(k.to_ascii_lowercase())
                    .or_default()
                    .push((k.clone(), v.clone()));
            }
        }
    }
    for (lk, pairs) in exact_models {
        let mut obj = Map::new();
        for (orig_k, val) in pairs {
            obj.insert(orig_k, val);
        }
        builder.insert_json(format!("cust_model:{lk}"), &Value::Object(obj)).unwrap();
        cust_model_count += 1;
    }
    if let Some(entities) = cust_entities_raw {
        for (k, v) in entities {
            if has_glob(k) {
                glob_entities.insert(k.clone(), v.clone());
            } else {
                known_cust_models.insert(k.clone());
                exact_entities
                    .entry(k.to_ascii_lowercase())
                    .or_default()
                    .push((k.clone(), v.clone()));
            }
        }
    }
    for (lk, pairs) in exact_entities {
        let mut obj = Map::new();
        for (orig_k, val) in pairs {
            obj.insert(orig_k, val);
        }
        builder.insert_json(format!("cust_ent:{lk}"), &Value::Object(obj)).unwrap();
        cust_ent_count += 1;
    }
    let globs_bundle = serde_json::json!({
        "models": Value::Object(glob_models),
        "entities": Value::Object(glob_entities),
        "global_converters": cust_doc.get("global_converters").cloned().unwrap_or_else(|| Value::Array(vec![])),
        "meta": cust_doc.get("meta").cloned().unwrap_or_else(|| Value::Object(Map::new())),
        "known_exact_count": known_cust_models.len(),
        "model_pattern_count": cust_model_total,
        "entity_pattern_count": cust_ent_total,
    });
    builder.insert_json("__meta__:cust_globs", &globs_bundle).unwrap();
    let known_cust_list: Vec<String> = known_cust_models.into_iter().collect();
    builder.insert_json("__meta__:cust_known_models", &known_cust_list).unwrap();

    // 3. miio2miot.json -> miio:<model_lower>
    let miio_doc = read_json_auto(&sources[2]);
    if let Some(m) = miio_doc.get("models").and_then(|v| v.as_object()) {
        let mut by_low: BTreeMap<String, Vec<(String, Value)>> = BTreeMap::new();
        for (k, v) in m {
            by_low.entry(k.to_ascii_lowercase()).or_default().push((k.clone(), v.clone()));
        }
        for (lk, pairs) in by_low {
            let mut obj = Map::new();
            for (orig_k, val) in pairs {
                obj.insert(orig_k, val);
            }
            builder.insert_json(format!("miio:{lk}"), &Value::Object(obj)).unwrap();
            miio_count += 1;
        }
    }

    // 4. spec_patches.json -> patch:<urn>
    let patch_doc = read_json_auto(&sources[3]);
    let mut patch_alias_count = 0usize;
    if let Some(patches) = patch_doc.get("patches").and_then(|v| v.as_object()) {
        for (urn, val) in patches {
            builder.insert_json(format!("patch:{urn}"), val).unwrap();
            patch_count += 1;
            if val.is_string() {
                patch_alias_count += 1;
            }
        }
    }

    // 5. product_names.json.gz -> pname:<model> = {"zh": ..., "en": ...}
    let pname_doc = read_json_auto(&sources[4]);
    let is_v2 = pname_doc.get("v").and_then(|v| v.as_i64()) == Some(2);
    let mut zh_map: BTreeMap<String, String> = BTreeMap::new();
    let mut en_map: BTreeMap<String, String> = BTreeMap::new();
    let extract_lang = |src: Option<&Value>, dst: &mut BTreeMap<String, String>| {
        let Some(obj) = src.and_then(|v| v.as_object()) else { return };
        if is_v2 {
            for (prefix, group) in obj {
                let Some(gmap) = group.as_object() else { continue };
                for (sub, val) in gmap {
                    if let Some(s) = val.as_str().map(|x| x.trim()).filter(|x| !x.is_empty()) {
                        let model = if prefix.is_empty() {
                            sub.clone()
                        } else {
                            format!("{prefix}.{sub}")
                        };
                        dst.insert(model, s.to_string());
                    }
                }
            }
        } else {
            for (k, val) in obj {
                if let Some(s) = val.as_str().map(|x| x.trim()).filter(|x| !x.is_empty()) {
                    dst.insert(k.clone(), s.to_string());
                }
            }
        }
    };
    extract_lang(pname_doc.get("zh"), &mut zh_map);
    extract_lang(pname_doc.get("en"), &mut en_map);
    let all_pn_models: BTreeSet<String> = zh_map.keys().chain(en_map.keys()).cloned().collect();
    for model in all_pn_models {
        let mut entry = Map::new();
        if let Some(z) = zh_map.get(&model) {
            entry.insert("zh".to_string(), Value::String(z.clone()));
        }
        if let Some(e) = en_map.get(&model) {
            entry.insert("en".to_string(), Value::String(e.clone()));
        }
        builder.insert_json(format!("pname:{model}"), &Value::Object(entry)).unwrap();
        pname_count += 1;
    }

    let (xg3_prof_count, xg3_model_count) = index_xg3_catalog(&mut builder, &xg3_path);

    let manifest = serde_json::json!({
        "urn_count": urn_count,
        "miio_count": miio_count,
        "patch_count": patch_count,
        "patch_alias_count": patch_alias_count,
        "pname_count": pname_count,
        "cust_model_count": cust_model_count,
        "cust_ent_count": cust_ent_count,
        "xg3_prof_count": xg3_prof_count,
        "xg3_model_count": xg3_model_count,
    });
    builder.insert_json("__meta__:manifest", &manifest).unwrap();

    let out_dir = PathBuf::from(env::var("OUT_DIR").unwrap());
    let target = env::var("TARGET").unwrap_or_else(|_| "unknown".to_string());
    println!("cargo:rustc-env=UNIHOME_BUILD_TARGET={target}");
    let archive_bytes = builder.build_bytes().expect("failed to build UHCB catalog");
    fs::write(out_dir.join("unihome_catalog.uhcb"), archive_bytes)
        .expect("failed to write unihome_catalog.uhcb");
}
