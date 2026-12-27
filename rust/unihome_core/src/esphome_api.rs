use crate::py_util::{
    dict_get_float_opt, dict_get_int_opt, dict_get_opt, dict_set, maybe_allow_threads, BytesLike,
};
use protocols_core::esphome_proto::{
    decode_auth_resp as rust_decode_auth, decode_device_info_resp_compat as rust_decode_devinfo,
    decode_entity_state as rust_decode_state, decode_hello_resp as rust_decode_hello,
    decode_list_entity as rust_decode_entity, encode_auth_req as rust_encode_auth,
    encode_button_cmd as rust_encode_button, encode_climate_cmd as rust_encode_climate,
    encode_cover_cmd as rust_encode_cover,
    encode_execute_service_req_with_api as rust_encode_exec_svc,
    encode_fan_cmd as rust_encode_fan, encode_get_time_resp as rust_encode_get_time,
    encode_hello_req_with_version as rust_encode_hello, encode_light_cmd as rust_encode_light,
    encode_lock_cmd as rust_encode_lock, encode_number_cmd as rust_encode_number,
    encode_select_cmd as rust_encode_select, encode_switch_cmd as rust_encode_switch,
    encode_text_cmd as rust_encode_text, encode_water_heater_cmd as rust_encode_water_heater,
    ClimateCmd, CoverCmd, EspHomeEntityOrService, EspHomeEntityState, FanCmd, LightCmd, LockCmd,
    WaterHeaterCmd,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyBytes, PyDict, PyList, PyTuple};

fn u32_vec_to_py<'py>(py: Python<'py>, items: &[u32]) -> PyResult<Bound<'py, PyTuple>> {
    Ok(PyTuple::new_bound(py, items.iter().copied()))
}

fn str_vec_to_py<'py>(py: Python<'py>, items: &[String]) -> PyResult<Bound<'py, PyTuple>> {
    Ok(PyTuple::new_bound(py, items.iter().map(|s| s.as_str())))
}

#[pyfunction]
pub fn esphome_decode_hello<'py>(
    py: Python<'py>,
    payload: BytesLike,
) -> PyResult<Bound<'py, PyDict>> {
    let h = rust_decode_hello(&payload).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "api_version_major", h.api_version_major);
    dict_set!(py, d, "api_version_minor", h.api_version_minor);
    dict_set!(py, d, "server_info", h.server_info);
    dict_set!(py, d, "name", h.name);
    Ok(d)
}

#[pyfunction]
pub fn esphome_decode_auth(payload: BytesLike) -> PyResult<bool> {
    let a = rust_decode_auth(&payload).map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(a.invalid_password)
}

#[pyfunction]
#[pyo3(signature = (payload, api_major = 1, api_minor = 10))]
pub fn esphome_decode_device_info<'py>(
    py: Python<'py>,
    payload: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] api_major: u32,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] api_minor: u32,
) -> PyResult<Bound<'py, PyDict>> {
    let info = rust_decode_devinfo(&payload, api_major, api_minor)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    let compat_flags = info.bluetooth_proxy_feature_flags_compat(api_major, api_minor);
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "uses_password", info.uses_password);
    dict_set!(py, d, "name", info.name);
    dict_set!(py, d, "mac_address", info.mac_address);
    dict_set!(py, d, "esphome_version", info.esphome_version);
    dict_set!(py, d, "compilation_time", info.compilation_time);
    dict_set!(py, d, "model", info.model);
    dict_set!(py, d, "has_deep_sleep", info.has_deep_sleep);
    dict_set!(py, d, "project_name", info.project_name);
    dict_set!(py, d, "project_version", info.project_version);
    dict_set!(py, d, "webserver_port", info.webserver_port);
    dict_set!(py, d, "legacy_bluetooth_proxy_version", info.legacy_bluetooth_proxy_version);
    dict_set!(py, d, "manufacturer", info.manufacturer);
    dict_set!(py, d, "friendly_name", info.friendly_name);
    dict_set!(py, d, "legacy_voice_assistant_version", info.legacy_voice_assistant_version);
    dict_set!(py, d, "bluetooth_proxy_feature_flags", info.bluetooth_proxy_feature_flags);
    dict_set!(py, d, "bluetooth_proxy_feature_flags_compat", compat_flags);
    dict_set!(py, d, "suggested_area", info.suggested_area);
    dict_set!(py, d, "voice_assistant_feature_flags", info.voice_assistant_feature_flags);
    dict_set!(py, d, "bluetooth_mac_address", info.bluetooth_mac_address);
    dict_set!(py, d, "api_encryption_supported", info.api_encryption_supported);
    Ok(d)
}

#[pyfunction]
#[pyo3(signature = (msg_type, payload, api_major = 1, api_minor = 10))]
pub fn esphome_decode_list_entity<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] msg_type: u32,
    payload: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] api_major: u32,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] api_minor: u32,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let Some(item) = rust_decode_entity(msg_type, &payload)
        .map_err(|e| PyValueError::new_err(e.to_string()))?
    else {
        return Ok(None);
    };
    let d = PyDict::new_bound(py);
    match item {
        EspHomeEntityOrService::Service(s) => {
            dict_set!(py, d, "kind", "service");
            dict_set!(py, d, "name", s.name);
            dict_set!(py, d, "key", s.key);
            dict_set!(py, d, "supports_response", s.supports_response);
            let args = PyList::empty_bound(py);
            for a in s.args {
                let ad = PyDict::new_bound(py);
                dict_set!(py, ad, "name", a.name);
                dict_set!(py, ad, "type", a.arg_type);
                args.append(ad)?;
            }
            dict_set!(py, d, "args", args);
        }
        EspHomeEntityOrService::Sensor(v) => {
            dict_set!(py, d, "kind", "sensor");
            dict_set!(py, d, "object_id", v.object_id);
            dict_set!(py, d, "key", v.key);
            dict_set!(py, d, "name", v.name);
            dict_set!(py, d, "icon", v.icon);
            dict_set!(py, d, "unit_of_measurement", v.unit_of_measurement);
            dict_set!(py, d, "accuracy_decimals", v.accuracy_decimals);
            dict_set!(py, d, "force_update", v.force_update);
            dict_set!(py, d, "device_class", v.device_class);
            dict_set!(py, d, "state_class", v.state_class);
            dict_set!(py, d, "disabled_by_default", v.disabled_by_default);
            dict_set!(py, d, "entity_category", v.entity_category);
            dict_set!(py, d, "device_id", v.device_id);
        }
        EspHomeEntityOrService::TextSensor(v) => {
            dict_set!(py, d, "kind", "text_sensor");
            dict_set!(py, d, "object_id", v.object_id);
            dict_set!(py, d, "key", v.key);
            dict_set!(py, d, "name", v.name);
            dict_set!(py, d, "icon", v.icon);
            dict_set!(py, d, "disabled_by_default", v.disabled_by_default);
            dict_set!(py, d, "entity_category", v.entity_category);
            dict_set!(py, d, "device_class", v.device_class);
            dict_set!(py, d, "device_id", v.device_id);
        }
        EspHomeEntityOrService::BinarySensor(v) => {
            dict_set!(py, d, "kind", "binary_sensor");
            dict_set!(py, d, "object_id", v.object_id);
            dict_set!(py, d, "key", v.key);
            dict_set!(py, d, "name", v.name);
            dict_set!(py, d, "device_class", v.device_class);
            dict_set!(py, d, "is_status_binary_sensor", v.is_status_binary_sensor);
            dict_set!(py, d, "disabled_by_default", v.disabled_by_default);
            dict_set!(py, d, "icon", v.icon);
            dict_set!(py, d, "entity_category", v.entity_category);
            dict_set!(py, d, "device_id", v.device_id);
        }
        EspHomeEntityOrService::Switch(v) => {
            dict_set!(py, d, "kind", "switch");
            dict_set!(py, d, "object_id", v.object_id);
            dict_set!(py, d, "key", v.key);
            dict_set!(py, d, "name", v.name);
            dict_set!(py, d, "icon", v.icon);
            dict_set!(py, d, "assumed_state", v.assumed_state);
            dict_set!(py, d, "disabled_by_default", v.disabled_by_default);
            dict_set!(py, d, "entity_category", v.entity_category);
            dict_set!(py, d, "device_class", v.device_class);
            dict_set!(py, d, "device_id", v.device_id);
        }
        EspHomeEntityOrService::Number(v) => {
            dict_set!(py, d, "kind", "number");
            dict_set!(py, d, "object_id", v.object_id);
            dict_set!(py, d, "key", v.key);
            dict_set!(py, d, "name", v.name);
            dict_set!(py, d, "icon", v.icon);
            dict_set!(py, d, "min_value", v.min_value);
            dict_set!(py, d, "max_value", v.max_value);
            dict_set!(py, d, "step", v.step);
            dict_set!(py, d, "disabled_by_default", v.disabled_by_default);
            dict_set!(py, d, "entity_category", v.entity_category);
            dict_set!(py, d, "unit_of_measurement", v.unit_of_measurement);
            dict_set!(py, d, "mode", v.mode);
            dict_set!(py, d, "device_class", v.device_class);
            dict_set!(py, d, "device_id", v.device_id);
        }
        EspHomeEntityOrService::Button(v) => {
            dict_set!(py, d, "kind", "button");
            dict_set!(py, d, "object_id", v.object_id);
            dict_set!(py, d, "key", v.key);
            dict_set!(py, d, "name", v.name);
            dict_set!(py, d, "icon", v.icon);
            dict_set!(py, d, "disabled_by_default", v.disabled_by_default);
            dict_set!(py, d, "entity_category", v.entity_category);
            dict_set!(py, d, "device_class", v.device_class);
            dict_set!(py, d, "device_id", v.device_id);
        }
        EspHomeEntityOrService::Light(v) => {
            dict_set!(py, d, "kind", "light");
            dict_set!(py, d, "object_id", v.object_id);
            dict_set!(py, d, "key", v.key);
            dict_set!(py, d, "name", v.name);
            dict_set!(py, d, "supported_color_modes", u32_vec_to_py(py, &v.supported_color_modes)?);
            dict_set!(py, d, "min_mireds", v.min_mireds);
            dict_set!(py, d, "max_mireds", v.max_mireds);
            dict_set!(py, d, "effects", str_vec_to_py(py, &v.effects)?);
            dict_set!(py, d, "disabled_by_default", v.disabled_by_default);
            dict_set!(py, d, "icon", v.icon);
            dict_set!(py, d, "entity_category", v.entity_category);
            dict_set!(py, d, "device_id", v.device_id);
        }
        EspHomeEntityOrService::Select(v) => {
            dict_set!(py, d, "kind", "select");
            dict_set!(py, d, "object_id", v.object_id);
            dict_set!(py, d, "key", v.key);
            dict_set!(py, d, "name", v.name);
            dict_set!(py, d, "icon", v.icon);
            dict_set!(py, d, "options", str_vec_to_py(py, &v.options)?);
            dict_set!(py, d, "disabled_by_default", v.disabled_by_default);
            dict_set!(py, d, "entity_category", v.entity_category);
            dict_set!(py, d, "device_id", v.device_id);
        }
        EspHomeEntityOrService::Climate(v) => {
            let legacy_presets = [1u32, 5u32]; // HOME / AWAY compat
            let supported_presets: &[u32] = if v.supported_presets.is_empty()
                && (api_major, api_minor) < (1, 5)
                && v.legacy_supports_away
            {
                &legacy_presets
            } else {
                &v.supported_presets
            };
            dict_set!(py, d, "kind", "climate");
            dict_set!(py, d, "object_id", v.object_id);
            dict_set!(py, d, "key", v.key);
            dict_set!(py, d, "name", v.name);
            dict_set!(py, d, "supports_current_temperature", v.supports_current_temperature);
            dict_set!(
                py,
                d,
                "supports_two_point_target_temperature",
                v.supports_two_point_target_temperature
            );
            dict_set!(py, d, "supported_modes", u32_vec_to_py(py, &v.supported_modes)?);
            dict_set!(py, d, "visual_min_temperature", v.visual_min_temperature);
            dict_set!(py, d, "visual_max_temperature", v.visual_max_temperature);
            dict_set!(py, d, "visual_target_temperature_step", v.visual_target_temperature_step);
            dict_set!(py, d, "supports_action", v.supports_action);
            dict_set!(py, d, "supported_fan_modes", u32_vec_to_py(py, &v.supported_fan_modes)?);
            dict_set!(py, d, "supported_swing_modes", u32_vec_to_py(py, &v.supported_swing_modes)?);
            dict_set!(
                py,
                d,
                "supported_custom_fan_modes",
                str_vec_to_py(py, &v.supported_custom_fan_modes)?
            );
            dict_set!(py, d, "supported_presets", u32_vec_to_py(py, supported_presets)?);
            dict_set!(
                py,
                d,
                "supported_custom_presets",
                str_vec_to_py(py, &v.supported_custom_presets)?
            );
            dict_set!(py, d, "disabled_by_default", v.disabled_by_default);
            dict_set!(py, d, "icon", v.icon);
            dict_set!(py, d, "entity_category", v.entity_category);
            dict_set!(py, d, "visual_current_temperature_step", v.visual_current_temperature_step);
            dict_set!(py, d, "supports_current_humidity", v.supports_current_humidity);
            dict_set!(py, d, "supports_target_humidity", v.supports_target_humidity);
            dict_set!(py, d, "visual_min_humidity", v.visual_min_humidity);
            dict_set!(py, d, "visual_max_humidity", v.visual_max_humidity);
            dict_set!(py, d, "device_id", v.device_id);
            dict_set!(py, d, "feature_flags", v.feature_flags);
            dict_set!(py, d, "temperature_unit", v.temperature_unit);
        }
        EspHomeEntityOrService::Cover(v) => {
            dict_set!(py, d, "kind", "cover");
            dict_set!(py, d, "object_id", v.object_id);
            dict_set!(py, d, "key", v.key);
            dict_set!(py, d, "name", v.name);
            dict_set!(py, d, "assumed_state", v.assumed_state);
            dict_set!(py, d, "supports_position", v.supports_position);
            dict_set!(py, d, "supports_tilt", v.supports_tilt);
            dict_set!(py, d, "device_class", v.device_class);
            dict_set!(py, d, "disabled_by_default", v.disabled_by_default);
            dict_set!(py, d, "icon", v.icon);
            dict_set!(py, d, "entity_category", v.entity_category);
            dict_set!(py, d, "supports_stop", v.supports_stop);
            dict_set!(py, d, "device_id", v.device_id);
            dict_set!(py, d, "supports_stop_tilt", v.supports_stop_tilt);
            dict_set!(py, d, "supports_toggle", v.supports_toggle);
        }
        EspHomeEntityOrService::Fan(v) => {
            dict_set!(py, d, "kind", "fan");
            dict_set!(py, d, "object_id", v.object_id);
            dict_set!(py, d, "key", v.key);
            dict_set!(py, d, "name", v.name);
            dict_set!(py, d, "supports_oscillation", v.supports_oscillation);
            dict_set!(py, d, "supports_speed", v.supports_speed);
            dict_set!(py, d, "supports_direction", v.supports_direction);
            dict_set!(py, d, "supported_speed_count", v.supported_speed_count);
            dict_set!(py, d, "disabled_by_default", v.disabled_by_default);
            dict_set!(py, d, "icon", v.icon);
            dict_set!(py, d, "entity_category", v.entity_category);
            dict_set!(py, d, "supported_preset_modes", str_vec_to_py(py, &v.supported_preset_modes)?);
            dict_set!(py, d, "device_id", v.device_id);
        }
        EspHomeEntityOrService::Lock(v) => {
            dict_set!(py, d, "kind", "lock");
            dict_set!(py, d, "object_id", v.object_id);
            dict_set!(py, d, "key", v.key);
            dict_set!(py, d, "name", v.name);
            dict_set!(py, d, "icon", v.icon);
            dict_set!(py, d, "disabled_by_default", v.disabled_by_default);
            dict_set!(py, d, "entity_category", v.entity_category);
            dict_set!(py, d, "assumed_state", v.assumed_state);
            dict_set!(py, d, "supports_open", v.supports_open);
            dict_set!(py, d, "requires_code", v.requires_code);
            dict_set!(py, d, "code_format", v.code_format);
            dict_set!(py, d, "device_id", v.device_id);
        }
        EspHomeEntityOrService::Text(v) => {
            dict_set!(py, d, "kind", "text");
            dict_set!(py, d, "object_id", v.object_id);
            dict_set!(py, d, "key", v.key);
            dict_set!(py, d, "name", v.name);
            dict_set!(py, d, "icon", v.icon);
            dict_set!(py, d, "disabled_by_default", v.disabled_by_default);
            dict_set!(py, d, "entity_category", v.entity_category);
            dict_set!(py, d, "min_length", v.min_length);
            dict_set!(py, d, "max_length", v.max_length);
            dict_set!(py, d, "pattern", v.pattern);
            dict_set!(py, d, "mode", v.mode);
            dict_set!(py, d, "device_id", v.device_id);
        }
        EspHomeEntityOrService::WaterHeater(v) => {
            dict_set!(py, d, "kind", "water_heater");
            dict_set!(py, d, "object_id", v.object_id);
            dict_set!(py, d, "key", v.key);
            dict_set!(py, d, "name", v.name);
            dict_set!(py, d, "icon", v.icon);
            dict_set!(py, d, "disabled_by_default", v.disabled_by_default);
            dict_set!(py, d, "entity_category", v.entity_category);
            dict_set!(py, d, "device_id", v.device_id);
            dict_set!(py, d, "min_temperature", v.min_temperature);
            dict_set!(py, d, "max_temperature", v.max_temperature);
            dict_set!(py, d, "target_temperature_step", v.target_temperature_step);
            dict_set!(py, d, "supported_modes", u32_vec_to_py(py, &v.supported_modes)?);
            dict_set!(py, d, "supported_features", v.supported_features);
            dict_set!(py, d, "temperature_unit", v.temperature_unit);
        }
    }
    Ok(Some(d))
}

fn entity_state_to_py_dict<'py>(
    py: Python<'py>,
    st: EspHomeEntityState,
) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new_bound(py);
    match st {
        EspHomeEntityState::BinarySensor(s) => {
            dict_set!(py, d, "kind", "binary_sensor");
            dict_set!(py, d, "key", s.key);
            dict_set!(py, d, "state", s.state);
            dict_set!(py, d, "missing_state", s.missing_state);
            dict_set!(py, d, "device_id", s.device_id);
        }
        EspHomeEntityState::Cover(s) => {
            dict_set!(py, d, "kind", "cover");
            dict_set!(py, d, "key", s.key);
            dict_set!(py, d, "legacy_state", s.legacy_state);
            dict_set!(py, d, "position", s.position);
            dict_set!(py, d, "tilt", s.tilt);
            dict_set!(py, d, "current_operation", s.current_operation);
            dict_set!(py, d, "device_id", s.device_id);
        }
        EspHomeEntityState::Fan(s) => {
            dict_set!(py, d, "kind", "fan");
            dict_set!(py, d, "key", s.key);
            dict_set!(py, d, "state", s.state);
            dict_set!(py, d, "oscillating", s.oscillating);
            dict_set!(py, d, "speed", s.speed);
            dict_set!(py, d, "direction", s.direction);
            dict_set!(py, d, "speed_level", s.speed_level);
            dict_set!(py, d, "preset_mode", s.preset_mode);
            dict_set!(py, d, "device_id", s.device_id);
        }
        EspHomeEntityState::Light(s) => {
            dict_set!(py, d, "kind", "light");
            dict_set!(py, d, "key", s.key);
            dict_set!(py, d, "state", s.state);
            dict_set!(py, d, "brightness", s.brightness);
            dict_set!(py, d, "color_mode", s.color_mode);
            dict_set!(py, d, "color_brightness", s.color_brightness);
            dict_set!(py, d, "red", s.red);
            dict_set!(py, d, "green", s.green);
            dict_set!(py, d, "blue", s.blue);
            dict_set!(py, d, "white", s.white);
            dict_set!(py, d, "color_temperature", s.color_temperature);
            dict_set!(py, d, "cold_white", s.cold_white);
            dict_set!(py, d, "warm_white", s.warm_white);
            dict_set!(py, d, "effect", s.effect);
            dict_set!(py, d, "device_id", s.device_id);
        }
        EspHomeEntityState::Sensor(s) => {
            dict_set!(py, d, "kind", "sensor");
            dict_set!(py, d, "key", s.key);
            dict_set!(py, d, "state", s.state);
            dict_set!(py, d, "missing_state", s.missing_state);
            dict_set!(py, d, "device_id", s.device_id);
        }
        EspHomeEntityState::Switch(s) => {
            dict_set!(py, d, "kind", "switch");
            dict_set!(py, d, "key", s.key);
            dict_set!(py, d, "state", s.state);
            dict_set!(py, d, "missing_state", s.missing_state);
            dict_set!(py, d, "device_id", s.device_id);
        }
        EspHomeEntityState::TextSensor(s) => {
            dict_set!(py, d, "kind", "text_sensor");
            dict_set!(py, d, "key", s.key);
            dict_set!(py, d, "state", s.state);
            dict_set!(py, d, "missing_state", s.missing_state);
            dict_set!(py, d, "device_id", s.device_id);
        }
        EspHomeEntityState::Climate(s) => {
            dict_set!(py, d, "kind", "climate");
            dict_set!(py, d, "key", s.key);
            dict_set!(py, d, "mode", s.mode);
            dict_set!(py, d, "current_temperature", s.current_temperature);
            dict_set!(py, d, "target_temperature", s.target_temperature);
            dict_set!(py, d, "target_temperature_low", s.target_temperature_low);
            dict_set!(py, d, "target_temperature_high", s.target_temperature_high);
            dict_set!(py, d, "unused_legacy_away", s.unused_legacy_away);
            dict_set!(py, d, "action", s.action);
            dict_set!(py, d, "fan_mode", s.fan_mode);
            dict_set!(py, d, "swing_mode", s.swing_mode);
            dict_set!(py, d, "custom_fan_mode", s.custom_fan_mode);
            dict_set!(py, d, "preset", s.preset);
            dict_set!(py, d, "custom_preset", s.custom_preset);
            dict_set!(py, d, "current_humidity", s.current_humidity);
            dict_set!(py, d, "target_humidity", s.target_humidity);
            dict_set!(py, d, "device_id", s.device_id);
            dict_set!(py, d, "missing_state", s.missing_state);
        }
        EspHomeEntityState::Number(s) => {
            dict_set!(py, d, "kind", "number");
            dict_set!(py, d, "key", s.key);
            dict_set!(py, d, "state", s.state);
            dict_set!(py, d, "missing_state", s.missing_state);
            dict_set!(py, d, "device_id", s.device_id);
        }
        EspHomeEntityState::Select(s) => {
            dict_set!(py, d, "kind", "select");
            dict_set!(py, d, "key", s.key);
            dict_set!(py, d, "state", s.state);
            dict_set!(py, d, "missing_state", s.missing_state);
            dict_set!(py, d, "device_id", s.device_id);
        }
        EspHomeEntityState::Lock(s) => {
            dict_set!(py, d, "kind", "lock");
            dict_set!(py, d, "key", s.key);
            dict_set!(py, d, "state", s.state);
            dict_set!(py, d, "device_id", s.device_id);
        }
        EspHomeEntityState::Text(s) => {
            dict_set!(py, d, "kind", "text");
            dict_set!(py, d, "key", s.key);
            dict_set!(py, d, "state", s.state);
            dict_set!(py, d, "missing_state", s.missing_state);
            dict_set!(py, d, "device_id", s.device_id);
        }
        EspHomeEntityState::WaterHeater(s) => {
            dict_set!(py, d, "kind", "water_heater");
            dict_set!(py, d, "key", s.key);
            dict_set!(py, d, "current_temperature", s.current_temperature);
            dict_set!(py, d, "target_temperature", s.target_temperature);
            dict_set!(py, d, "mode", s.mode);
            dict_set!(py, d, "device_id", s.device_id);
            dict_set!(py, d, "state", s.state);
            dict_set!(py, d, "target_temperature_low", s.target_temperature_low);
            dict_set!(py, d, "target_temperature_high", s.target_temperature_high);
            dict_set!(py, d, "missing_state", s.missing_state);
        }
    }
    Ok(d)
}

#[pyfunction]
pub fn esphome_decode_entity_state<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] msg_type: u32,
    payload: BytesLike,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let Some(st) =
        rust_decode_state(msg_type, &payload).map_err(|e| PyValueError::new_err(e.to_string()))?
    else {
        return Ok(None);
    };
    Ok(Some(entity_state_to_py_dict(py, st)?))
}

#[pyclass(name = "NativeEsphomeEntityStateGate")]
pub struct PyNativeEsphomeEntityStateGate {
    inner: std::sync::Mutex<protocols_core::esphome_proto::EsphomeEntityStateGate>,
}

#[pymethods]
impl PyNativeEsphomeEntityStateGate {
    #[new]
    #[pyo3(signature = (float_eps = 1e-5, max_entries = 2048))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f32_strict")] float_eps: f32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_entries: usize,
    ) -> PyResult<Self> {
        if !float_eps.is_finite() || float_eps < 0.0 {
            return Err(PyValueError::new_err("float_eps must be finite and >= 0"));
        }
        Ok(Self {
            inner: std::sync::Mutex::new(protocols_core::esphome_proto::EsphomeEntityStateGate::new(
                float_eps,
                max_entries,
            )),
        })
    }

    pub fn decode_and_filter<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] msg_type: u32,
        payload: BytesLike,
    ) -> PyResult<Option<Bound<'py, PyDict>>> {
        let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let st = g
            .decode_and_filter(msg_type, &payload)
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        drop(g);
        st.map(|s| entity_state_to_py_dict(py, s)).transpose()
    }

    pub fn invalidate_key(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] key: u32,
    ) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .invalidate_key(key);
    }

    pub fn clear(&self) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).clear();
    }

    pub fn stats(&self) -> (u64, u64, usize) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).stats()
    }
}

#[pyclass(name = "NativeEspHomeProxyPool")]
pub struct PyNativeEspHomeProxyPool {
    inner: std::sync::Mutex<mesh_core::EspHomeProxyPoolCore>,
}

#[pymethods]
impl PyNativeEspHomeProxyPool {
    #[new]
    #[pyo3(signature = (rssi_ttl_s = 180.0, ema_alpha = 0.30, breaker_threshold = 3, breaker_base_cooldown_s = 15.0, breaker_max_cooldown_s = 120.0))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] rssi_ttl_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] ema_alpha: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] breaker_threshold: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] breaker_base_cooldown_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] breaker_max_cooldown_s: f64,
    ) -> Self {
        Self {
            inner: std::sync::Mutex::new(mesh_core::EspHomeProxyPoolCore::new(
                rssi_ttl_s,
                ema_alpha,
                breaker_threshold,
                breaker_base_cooldown_s,
                breaker_max_cooldown_s,
            )),
        }
    }

    #[allow(clippy::too_many_arguments)]
    #[pyo3(signature = (proxy_key, connected, supports_adv_tx, free_slots = 3, max_slots = 3, success_rate = 1.0, link_penalty = 0.0))]
    pub fn upsert_proxy(
        &self,
        proxy_key: &str,
        connected: bool,
        supports_adv_tx: bool,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] free_slots: u8,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] max_slots: u8,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] success_rate: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] link_penalty: f64,
    ) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).upsert_proxy(
            proxy_key,
            connected,
            supports_adv_tx,
            free_slots,
            max_slots,
            success_rate,
            link_penalty,
        );
    }

    pub fn remove_proxy(&self, proxy_key: &str) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).remove_proxy(proxy_key);
    }

    pub fn observe_rssi(
        &self,
        mac: &str,
        proxy_key: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] rssi: i32,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
    ) -> f64 {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .observe_rssi(mac, proxy_key, rssi, now)
    }

    pub fn set_rssi_snapshot(
        &self,
        mac: &str,
        proxy_key: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] ema_rssi: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] last_seen: f64,
    ) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .set_rssi_snapshot(mac, proxy_key, ema_rssi, last_seen);
    }

    pub fn set_breaker_state(
        &self,
        proxy_key: &str,
        state: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
    ) {
        let parsed = mesh_core::ProxyBreakerState::from_mode_str(state);
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .set_breaker_state(proxy_key, parsed, now);
    }

    pub fn record_tx_success(&self, proxy_key: &str) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).record_tx_success(proxy_key);
    }

    #[pyo3(signature = (proxy_key, now, reason = "tx_failed"))]
    pub fn record_tx_failure(
        &self,
        proxy_key: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
        reason: &str,
    ) -> &'static str {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record_tx_failure(proxy_key, now, reason)
            .as_str()
    }

    #[pyo3(signature = (proxy_key, now, cooldown_s = 30.0, reason = "tripped"))]
    pub fn trip_breaker(
        &self,
        proxy_key: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] cooldown_s: f64,
        reason: &str,
    ) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .trip_breaker(proxy_key, now, cooldown_s, reason);
    }

    pub fn breaker_state(
        &self,
        proxy_key: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
    ) -> &'static str {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .breaker_state(proxy_key, now)
            .as_str()
    }

    pub fn elect_cluster_roles(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
    ) -> (Option<String>, Option<String>) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).elect_cluster_roles(now)
    }

    #[pyo3(signature = (mac, require_adv_tx = false, require_free_slot = false, now = 0.0))]
    pub fn resolve_device_assignment(
        &self,
        mac: &str,
        require_adv_tx: bool,
        require_free_slot: bool,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
    ) -> (Option<String>, Option<String>) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .resolve_device_assignment(mac, require_adv_tx, require_free_slot, now)
    }

    #[pyo3(signature = (target_mac, sessions, now, owner_override = None))]
    pub fn rank_gatt_sessions(
        &self,
        target_mac: &str,
        sessions: Vec<(usize, String, String, f64)>,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
        owner_override: Option<&str>,
    ) -> Vec<usize> {
        let cands: Vec<mesh_core::GattSessionCandidate<'_>> = sessions
            .iter()
            .map(|(idx, pk, bmac, rssi)| mesh_core::GattSessionCandidate {
                index: *idx,
                proxy_key: pk.as_str(),
                ble_mac: bmac.as_str(),
                session_rssi: if rssi.is_finite() { *rssi } else { -127.0 },
            })
            .collect();
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .rank_gatt_sessions(target_mac, owner_override, &cands, now)
    }

    #[pyo3(signature = (target_mac, retry_attempt, now, owner_override = None, backup_override = None, include_open_on_attempt_zero = false))]
    pub fn rank_adv_tx_proxies(
        &self,
        target_mac: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] retry_attempt: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
        owner_override: Option<&str>,
        backup_override: Option<&str>,
        include_open_on_attempt_zero: bool,
    ) -> Vec<String> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .rank_adv_tx_proxies_ext(
                target_mac,
                retry_attempt,
                owner_override,
                backup_override,
                now,
                include_open_on_attempt_zero,
            )
    }
}

#[pyfunction]
#[pyo3(signature = (client_info = "UniHome", api_major = 1, api_minor = 10))]
pub fn esphome_encode_hello<'py>(
    py: Python<'py>,
    client_info: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] api_major: u32,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] api_minor: u32,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &rust_encode_hello(client_info, api_major, api_minor))
}

#[pyfunction]
pub fn esphome_encode_auth<'py>(py: Python<'py>, password: &str) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &rust_encode_auth(password))
}

#[pyfunction]
#[pyo3(signature = (epoch_seconds, timezone = ""))]
pub fn esphome_encode_get_time_resp<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] epoch_seconds: u32,
    timezone: &str,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &rust_encode_get_time(epoch_seconds, timezone))
}

#[pyfunction]
#[pyo3(signature = (key, arg_specs, args_json, call_id = None, return_response = false, api_major = 1, api_minor = 10))]
pub fn esphome_encode_execute_service<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] key: u32,
    arg_specs: Vec<(String, u32)>,
    args_json: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u32>")] call_id: Option<u32>,
    return_response: bool,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] api_major: u32,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] api_minor: u32,
) -> PyResult<Bound<'py, PyBytes>> {
    let raw = maybe_allow_threads!(
        py,
        args_json.len(),
        (|| -> Result<Vec<u8>, String> {
            let args_val: serde_json::Value = serde_json::from_str(args_json)
                .map_err(|e| format!("invalid args_json: {e}"))?;
            let specs_ref: Vec<(&str, u32)> = arg_specs.iter().map(|(n, t)| (n.as_str(), *t)).collect();
            rust_encode_exec_svc(
                key,
                &specs_ref,
                &args_val,
                call_id,
                return_response,
                api_major,
                api_minor,
            )
            .map_err(|e| e.to_string())
        })()
    )
    .map_err(PyValueError::new_err)?;
    Ok(PyBytes::new_bound(py, &raw))
}

#[pyfunction]
pub fn esphome_encode_switch_cmd<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] key: u32,
    state: bool,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &rust_encode_switch(key, state))
}

#[pyfunction]
pub fn esphome_encode_number_cmd<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] key: u32,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f32_strict")] state: f32,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &rust_encode_number(key, state))
}

#[pyfunction]
pub fn esphome_encode_button_cmd<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] key: u32,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &rust_encode_button(key))
}

#[pyfunction]
pub fn esphome_encode_select_cmd<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] key: u32,
    state: &str,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &rust_encode_select(key, state))
}

#[pyfunction]
pub fn esphome_encode_text_cmd<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] key: u32,
    state: &str,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &rust_encode_text(key, state))
}

#[pyfunction]
pub fn esphome_encode_light_cmd<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] key: u32,
    params: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyBytes>> {
    let rgb = match params.get_item(pyo3::intern!(py, "rgb"))? {
        Some(v) if !v.is_none() => Some(crate::py_util::extract_f32_tuple3_strict(&v)?),
        _ => None,
    };
    let cmd = LightCmd {
        key,
        state: dict_get_opt!(py, params, "state"),
        brightness: dict_get_float_opt!(py, params, "brightness"),
        color_mode: dict_get_int_opt!(py, params, "color_mode"),
        color_brightness: dict_get_float_opt!(py, params, "color_brightness"),
        rgb,
        white: dict_get_float_opt!(py, params, "white"),
        color_temperature: dict_get_float_opt!(py, params, "color_temperature"),
        cold_white: dict_get_float_opt!(py, params, "cold_white"),
        warm_white: dict_get_float_opt!(py, params, "warm_white"),
        transition_length: dict_get_int_opt!(py, params, "transition_length"),
        flash_length: dict_get_int_opt!(py, params, "flash_length"),
        effect: dict_get_opt!(py, params, "effect"),
        device_id: dict_get_int_opt!(py, params, "device_id"),
    };
    Ok(PyBytes::new_bound(py, &rust_encode_light(&cmd)))
}

#[pyfunction]
pub fn esphome_encode_climate_cmd<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] key: u32,
    params: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyBytes>> {
    let cmd = ClimateCmd {
        key,
        mode: dict_get_int_opt!(py, params, "mode"),
        target_temperature: dict_get_float_opt!(py, params, "target_temperature"),
        target_temperature_low: dict_get_float_opt!(py, params, "target_temperature_low"),
        target_temperature_high: dict_get_float_opt!(py, params, "target_temperature_high"),
        fan_mode: dict_get_int_opt!(py, params, "fan_mode"),
        swing_mode: dict_get_int_opt!(py, params, "swing_mode"),
        custom_fan_mode: dict_get_opt!(py, params, "custom_fan_mode"),
        preset: dict_get_int_opt!(py, params, "preset"),
        custom_preset: dict_get_opt!(py, params, "custom_preset"),
        target_humidity: dict_get_float_opt!(py, params, "target_humidity"),
        device_id: dict_get_int_opt!(py, params, "device_id"),
    };
    Ok(PyBytes::new_bound(py, &rust_encode_climate(&cmd)))
}

#[pyfunction]
pub fn esphome_encode_cover_cmd<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] key: u32,
    params: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyBytes>> {
    let cmd = CoverCmd {
        key,
        legacy_command: dict_get_int_opt!(py, params, "legacy_command"),
        position: dict_get_float_opt!(py, params, "position"),
        tilt: dict_get_float_opt!(py, params, "tilt"),
        stop: dict_get_opt!(py, params, "stop").unwrap_or(false),
        stop_tilt: dict_get_opt!(py, params, "stop_tilt").unwrap_or(false),
        toggle: dict_get_opt!(py, params, "toggle").unwrap_or(false),
        device_id: dict_get_int_opt!(py, params, "device_id"),
    };
    Ok(PyBytes::new_bound(py, &rust_encode_cover(&cmd)))
}

#[pyfunction]
pub fn esphome_encode_fan_cmd<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] key: u32,
    params: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyBytes>> {
    let cmd = FanCmd {
        key,
        state: dict_get_opt!(py, params, "state"),
        speed: dict_get_int_opt!(py, params, "speed"),
        oscillating: dict_get_opt!(py, params, "oscillating"),
        direction: dict_get_int_opt!(py, params, "direction"),
        speed_level: dict_get_int_opt!(py, params, "speed_level"),
        preset_mode: dict_get_opt!(py, params, "preset_mode"),
        device_id: dict_get_int_opt!(py, params, "device_id"),
    };
    Ok(PyBytes::new_bound(py, &rust_encode_fan(&cmd)))
}

#[pyfunction]
#[pyo3(signature = (key, command, code = None, device_id = None))]
pub fn esphome_encode_lock_cmd<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] key: u32,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] command: u32,
    code: Option<String>,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u32>")] device_id: Option<u32>,
) -> Bound<'py, PyBytes> {
    let cmd = LockCmd {
        key,
        command,
        code,
        device_id,
    };
    PyBytes::new_bound(py, &rust_encode_lock(&cmd))
}

#[pyfunction]
pub fn esphome_encode_water_heater_cmd<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] key: u32,
    params: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyBytes>> {
    let cmd = WaterHeaterCmd {
        key,
        mode: dict_get_int_opt!(py, params, "mode"),
        target_temperature: dict_get_float_opt!(py, params, "target_temperature"),
        target_temperature_low: dict_get_float_opt!(py, params, "target_temperature_low"),
        target_temperature_high: dict_get_float_opt!(py, params, "target_temperature_high"),
        on: dict_get_opt!(py, params, "on"),
        away: dict_get_opt!(py, params, "away"),
        device_id: dict_get_int_opt!(py, params, "device_id"),
    };
    Ok(PyBytes::new_bound(py, &rust_encode_water_heater(&cmd)))
}

#[allow(dead_code)]
fn _unused_any_check(_: &Bound<'_, PyAny>) {}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PyNativeEsphomeEntityStateGate>()?;
    m.add_class::<PyNativeEspHomeProxyPool>()?;
    m.add_function(wrap_pyfunction!(esphome_decode_hello, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_decode_auth, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_decode_device_info, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_decode_list_entity, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_decode_entity_state, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_hello, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_auth, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_get_time_resp, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_execute_service, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_switch_cmd, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_number_cmd, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_button_cmd, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_select_cmd, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_text_cmd, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_light_cmd, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_climate_cmd, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_cover_cmd, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_fan_cmd, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_lock_cmd, m)?)?;
    m.add_function(wrap_pyfunction!(esphome_encode_water_heater_cmd, m)?)?;
    Ok(())
}
