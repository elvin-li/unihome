use pyo3::buffer::PyBuffer;
use pyo3::exceptions::{PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{
    PyBool, PyByteArray, PyBytes, PyDict, PyFloat, PyInt, PyList, PyMapping, PySequence, PyString,
    PyTuple,
};
use serde_json::{Map, Number, Value};
use std::ops::Deref;

/// Zero-copy for immutable `bytes` (`PyBytes`), safe snapshot for `bytearray` / `memoryview`.
pub enum BytesLike {
    Bytes(Py<PyBytes>, *const u8, usize),
    Owned(Vec<u8>),
}

// SAFETY: `Py<PyBytes>` is Send + Sync and Python `bytes` storage is immutable for its lifetime.
unsafe impl Send for BytesLike {}
unsafe impl Sync for BytesLike {}

impl BytesLike {
    #[inline]
    pub fn as_slice(&self) -> &[u8] {
        match self {
            Self::Bytes(_, ptr, len) => {
                if *len == 0 {
                    &[]
                } else {
                    // SAFETY: strong ref `Py<PyBytes>` keeps the immutable `PyBytes` buffer alive.
                    unsafe { std::slice::from_raw_parts(*ptr, *len) }
                }
            }
            Self::Owned(v) => v.as_slice(),
        }
    }

    #[inline]
    pub fn into_vec(self) -> Vec<u8> {
        match self {
            Self::Bytes(_, ptr, len) => {
                if len == 0 {
                    Vec::new()
                } else {
                    // SAFETY: strong ref `Py<PyBytes>` keeps immutable buffer alive until end of match arm.
                    unsafe { std::slice::from_raw_parts(ptr, len) }.to_vec()
                }
            }
            Self::Owned(v) => v,
        }
    }
}

impl Deref for BytesLike {
    type Target = [u8];

    #[inline]
    fn deref(&self) -> &[u8] {
        self.as_slice()
    }
}

impl<'py> FromPyObject<'py> for BytesLike {
    fn extract_bound(ob: &Bound<'py, PyAny>) -> PyResult<Self> {
        if let Ok(b) = ob.downcast::<PyBytes>() {
            let s = b.as_bytes();
            return Ok(Self::Bytes(b.clone().unbind(), s.as_ptr(), s.len()));
        }
        if let Ok(ba) = ob.downcast::<PyByteArray>() {
            // SAFETY: GIL is held and `to_vec()` immediately copies before releasing it.
            return Ok(Self::Owned(unsafe { ba.as_bytes() }.to_vec()));
        }
        if let Ok(buf) = PyBuffer::<u8>::get_bound(ob) {
            return Ok(Self::Owned(buf.to_vec(ob.py())?));
        }
        Err(PyTypeError::new_err(
            "expected bytes, bytearray, or bytes-like buffer",
        ))
    }
}

pub const GIL_RELEASE_MIN_BYTES: usize = 4096;
pub const MAX_TRACKED_MACS: usize = 65_536;

macro_rules! maybe_allow_threads {
    ($py:expr, $len:expr, $body:expr) => {
        if $len >= $crate::py_util::GIL_RELEASE_MIN_BYTES {
            $py.allow_threads(|| $body)
        } else {
            $body
        }
    };
}

macro_rules! dict_set {
    ($py:expr, $dict:expr, $key:literal, $val:expr) => {
        $dict.set_item(::pyo3::intern!($py, $key), $val)?
    };
}

macro_rules! dict_get_opt {
    ($py:expr, $dict:expr, $key:literal) => {
        $crate::py_util::opt_item($dict, ::pyo3::intern!($py, $key))?
    };
}

macro_rules! dict_get_int_opt {
    ($py:expr, $dict:expr, $key:literal) => {
        $crate::py_util::opt_int_item($dict, ::pyo3::intern!($py, $key))?
    };
}

macro_rules! dict_get_float_opt {
    ($py:expr, $dict:expr, $key:literal) => {
        $crate::py_util::opt_float_item($dict, ::pyo3::intern!($py, $key))?
    };
}

pub(crate) use dict_get_float_opt;
pub(crate) use dict_get_int_opt;
pub(crate) use dict_get_opt;
pub(crate) use dict_set;
pub(crate) use maybe_allow_threads;

#[inline]
pub fn extract_mac_u64(obj: &Bound<'_, PyAny>) -> PyResult<u64> {
    if obj.is_instance_of::<PyBool>() {
        return Err(PyTypeError::new_err("tracked MAC cannot be bool"));
    }
    obj.extract::<u64>()
}

#[inline]
pub fn extract_int_strict<'py, T: FromPyObject<'py>>(v: &Bound<'py, PyAny>) -> PyResult<T> {
    if v.is_instance_of::<PyBool>() {
        return Err(PyTypeError::new_err("integer field cannot be bool"));
    }
    v.extract::<T>()
}

#[inline]
pub fn extract_float_strict<'py, T: FromPyObject<'py>>(v: &Bound<'py, PyAny>) -> PyResult<T> {
    if v.is_instance_of::<PyBool>() {
        return Err(PyTypeError::new_err("float field cannot be bool"));
    }
    v.extract::<T>()
}

#[inline]
pub fn extract_opt_int_strict<'py, T: FromPyObject<'py>>(
    v: &Bound<'py, PyAny>,
) -> PyResult<Option<T>> {
    if v.is_none() {
        return Ok(None);
    }
    extract_int_strict(v).map(Some)
}

#[inline]
pub fn extract_u8_strict(v: &Bound<'_, PyAny>) -> PyResult<u8> {
    let iv: i64 = extract_int_strict(v)?;
    u8::try_from(iv).map_err(|_| PyValueError::new_err(format!("integer out of u8 range (0..=255): {iv}")))
}

#[inline]
pub fn extract_u16_strict(v: &Bound<'_, PyAny>) -> PyResult<u16> {
    let iv: i64 = extract_int_strict(v)?;
    u16::try_from(iv).map_err(|_| PyValueError::new_err(format!("integer out of u16 range (0..=65535): {iv}")))
}

#[inline]
pub fn extract_u8_tuple3_strict(v: &Bound<'_, PyAny>) -> PyResult<(u8, u8, u8)> {
    let (a, b, c): (Bound<'_, PyAny>, Bound<'_, PyAny>, Bound<'_, PyAny>) = v.extract()?;
    Ok((extract_u8_strict(&a)?, extract_u8_strict(&b)?, extract_u8_strict(&c)?))
}

#[inline]
pub fn opt_item<'py, T: FromPyObject<'py>>(
    d: &Bound<'py, PyDict>,
    key: &Bound<'py, PyString>,
) -> PyResult<Option<T>> {
    match d.get_item(key)? {
        Some(v) if !v.is_none() => Ok(Some(v.extract::<T>()?)),
        _ => Ok(None),
    }
}

#[inline]
pub fn opt_int_item<'py, T: FromPyObject<'py>>(
    d: &Bound<'py, PyDict>,
    key: &Bound<'py, PyString>,
) -> PyResult<Option<T>> {
    match d.get_item(key)? {
        Some(v) if !v.is_none() => Ok(Some(extract_int_strict(&v)?)),
        _ => Ok(None),
    }
}

#[inline]
pub fn opt_float_item<'py>(
    d: &Bound<'py, PyDict>,
    key: &Bound<'py, PyString>,
) -> PyResult<Option<f32>> {
    match d.get_item(key)? {
        Some(v) if !v.is_none() => Ok(Some(extract_finite_f32_strict(&v)?)),
        _ => Ok(None),
    }
}

pub fn serde_val_to_py(py: Python<'_>, val: &Value) -> PyResult<PyObject> {
    Ok(match val {
        Value::Null => py.None(),
        Value::Bool(b) => b.into_py(py),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                i.into_py(py)
            } else if let Some(u) = n.as_u64() {
                u.into_py(py)
            } else if let Some(f) = n.as_f64() {
                f.into_py(py)
            } else {
                py.None()
            }
        }
        Value::String(s) => s.into_py(py),
        Value::Array(arr) => {
            let mut items = Vec::with_capacity(arr.len());
            for item in arr {
                items.push(serde_val_to_py(py, item)?);
            }
            PyList::new_bound(py, items).into_py(py)
        }
        Value::Object(map) => serde_map_to_py_dict(py, map)?.into_py(py),
    })
}

pub fn serde_map_to_py_dict<'py>(
    py: Python<'py>,
    map: &Map<String, Value>,
) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new_bound(py);
    for (k, v) in map {
        let py_v = serde_val_to_py(py, v)?;
        match k.as_str() {
            "did" => d.set_item(::pyo3::intern!(py, "did"), py_v)?,
            "siid" => d.set_item(::pyo3::intern!(py, "siid"), py_v)?,
            "piid" => d.set_item(::pyo3::intern!(py, "piid"), py_v)?,
            "aiid" => d.set_item(::pyo3::intern!(py, "aiid"), py_v)?,
            "eiid" => d.set_item(::pyo3::intern!(py, "eiid"), py_v)?,
            "value" => d.set_item(::pyo3::intern!(py, "value"), py_v)?,
            "code" => d.set_item(::pyo3::intern!(py, "code"), py_v)?,
            "ts" => d.set_item(::pyo3::intern!(py, "ts"), py_v)?,
            "src" => d.set_item(::pyo3::intern!(py, "src"), py_v)?,
            "state" => d.set_item(::pyo3::intern!(py, "state"), py_v)?,
            "entity_id" => d.set_item(::pyo3::intern!(py, "entity_id"), py_v)?,
            "domain" => d.set_item(::pyo3::intern!(py, "domain"), py_v)?,
            _ => d.set_item(k, py_v)?,
        }
    }
    Ok(d)
}

#[allow(dead_code)]
pub fn py_any_to_serde_val(obj: &Bound<'_, PyAny>, depth: usize) -> PyResult<Value> {
    if depth > 64 {
        return Err(PyValueError::new_err("Python value nested too deeply"));
    }
    if obj.is_none() {
        return Ok(Value::Null);
    }
    if obj.is_instance_of::<PyBool>() {
        return Ok(Value::Bool(obj.extract::<bool>()?));
    }
    if obj.is_instance_of::<PyInt>() {
        if let Ok(iv) = obj.extract::<i64>() {
            return Ok(Value::Number(Number::from(iv)));
        }
        if let Ok(uv) = obj.extract::<u64>() {
            return Ok(Value::Number(Number::from(uv)));
        }
        let s = obj.str()?.to_str()?.to_owned();
        return Ok(Value::String(s));
    }
    if obj.is_instance_of::<PyFloat>() {
        let fv = obj.extract::<f64>()?;
        return match Number::from_f64(fv) {
            Some(n) => Ok(Value::Number(n)),
            None => Err(PyValueError::new_err("non-finite float is not valid JSON")),
        };
    }
    if obj.is_instance_of::<PyString>() {
        let s = obj.downcast::<PyString>()?.to_str()?.to_owned();
        return Ok(Value::String(s));
    }
    if obj.is_instance_of::<PyDict>() {
        let dct = obj.downcast::<PyDict>()?;
        return Ok(Value::Object(py_dict_to_serde_map(dct, depth + 1)?));
    }
    if obj.is_instance_of::<PyList>() {
        let lst = obj.downcast::<PyList>()?;
        let mut out = Vec::with_capacity(lst.len());
        for item in lst.iter() {
            out.push(py_any_to_serde_val(&item, depth + 1)?);
        }
        return Ok(Value::Array(out));
    }
    if obj.is_instance_of::<PyTuple>() {
        let tup = obj.downcast::<PyTuple>()?;
        let mut out = Vec::with_capacity(tup.len());
        for item in tup.iter() {
            out.push(py_any_to_serde_val(&item, depth + 1)?);
        }
        return Ok(Value::Array(out));
    }
    if let Ok(b) = obj.downcast::<PyBytes>() {
        return Ok(Value::Array(
            b.as_bytes().iter().map(|&byte| Value::Number(byte.into())).collect(),
        ));
    }
    if let Ok(ba) = obj.downcast::<PyByteArray>() {
        // SAFETY: GIL is held and bytes are copied immediately into `Value::Array`.
        let s = unsafe { ba.as_bytes() };
        return Ok(Value::Array(
            s.iter().map(|&byte| Value::Number(byte.into())).collect(),
        ));
    }
    if let Ok(mapping) = obj.downcast::<PyMapping>() {
        let items = mapping.items()?;
        let mut out = Map::with_capacity(items.len().unwrap_or(0));
        for item in items.iter()? {
            let (k, v): (Bound<'_, PyAny>, Bound<'_, PyAny>) = item?.extract()?;
            let ks = if k.is_instance_of::<PyString>() {
                k.downcast::<PyString>()?.to_str()?.to_owned()
            } else {
                k.str()?.to_str()?.to_owned()
            };
            out.insert(ks, py_any_to_serde_val(&v, depth + 1)?);
        }
        return Ok(Value::Object(out));
    }
    if let Ok(seq) = obj.downcast::<PySequence>() {
        if let Ok(len) = seq.len() {
            let mut out = Vec::with_capacity(len);
            for idx in 0..len {
                let item = seq.get_item(idx)?;
                out.push(py_any_to_serde_val(&item, depth + 1)?);
            }
            return Ok(Value::Array(out));
        }
    }
    let s = obj.str()?.to_str()?.to_owned();
    Ok(Value::String(s))
}

#[allow(dead_code)]
pub fn py_dict_to_serde_map(dct: &Bound<'_, PyDict>, depth: usize) -> PyResult<Map<String, Value>> {
    if depth > 64 {
        return Err(PyValueError::new_err("Python dict nested too deeply"));
    }
    let mut out = Map::with_capacity(dct.len());
    for (k, v) in dct.iter() {
        let ks = if k.is_instance_of::<PyString>() {
            k.downcast::<PyString>()?.to_str()?.to_owned()
        } else {
            k.str()?.to_str()?.to_owned()
        };
        out.insert(ks, py_any_to_serde_val(&v, depth + 1)?);
    }
    Ok(out)
}

#[inline]
pub fn extract_finite_f64_strict(v: &Bound<'_, PyAny>) -> PyResult<f64> {
    let f: f64 = extract_float_strict(v)?;
    if !f.is_finite() {
        return Err(PyValueError::new_err("float field must be finite (no NaN/Inf)"));
    }
    Ok(f)
}

#[inline]
pub fn extract_opt_finite_f64_strict(v: &Bound<'_, PyAny>) -> PyResult<Option<f64>> {
    if v.is_none() {
        return Ok(None);
    }
    extract_finite_f64_strict(v).map(Some)
}

#[inline]
pub fn extract_finite_f32_strict(v: &Bound<'_, PyAny>) -> PyResult<f32> {
    let f = extract_finite_f64_strict(v)? as f32;
    if !f.is_finite() {
        return Err(PyValueError::new_err("float field out of finite f32 range"));
    }
    Ok(f)
}

#[inline]
pub fn extract_opt_finite_f32_strict(v: &Bound<'_, PyAny>) -> PyResult<Option<f32>> {
    if v.is_none() {
        return Ok(None);
    }
    extract_finite_f32_strict(v).map(Some)
}

#[inline]
pub fn extract_f32_tuple3_strict(v: &Bound<'_, PyAny>) -> PyResult<(f32, f32, f32)> {
    let [a, b, c]: [Bound<'_, PyAny>; 3] = v.extract()?;
    Ok((
        extract_finite_f32_strict(&a)?,
        extract_finite_f32_strict(&b)?,
        extract_finite_f32_strict(&c)?,
    ))
}

#[inline]
pub fn extract_finite_f64_tuple3(v: &Bound<'_, PyAny>) -> PyResult<(f64, f64, f64)> {
    let [a, b, c]: [Bound<'_, PyAny>; 3] = v.extract()?;
    Ok((
        extract_finite_f64_strict(&a)?,
        extract_finite_f64_strict(&b)?,
        extract_finite_f64_strict(&c)?,
    ))
}

#[inline]
pub fn extract_opt_finite_f64_tuple3(v: &Bound<'_, PyAny>) -> PyResult<Option<(f64, f64, f64)>> {
    if v.is_none() {
        return Ok(None);
    }
    extract_finite_f64_tuple3(v).map(Some)
}

#[inline]
pub fn extract_finite_f64_tuple4(v: &Bound<'_, PyAny>) -> PyResult<(f64, f64, f64, f64)> {
    let [a, b, c, d]: [Bound<'_, PyAny>; 4] = v.extract()?;
    Ok((
        extract_finite_f64_strict(&a)?,
        extract_finite_f64_strict(&b)?,
        extract_finite_f64_strict(&c)?,
        extract_finite_f64_strict(&d)?,
    ))
}

pub fn extract_finite_f64_vec(v: &Bound<'_, PyAny>) -> PyResult<Vec<f64>> {
    let mut out = Vec::with_capacity(v.len().unwrap_or(0));
    for item in v.iter()? {
        out.push(extract_finite_f64_strict(&item?)?);
    }
    Ok(out)
}

pub fn extract_f64_vec_no_bool(v: &Bound<'_, PyAny>) -> PyResult<Vec<f64>> {
    let mut out = Vec::with_capacity(v.len().unwrap_or(0));
    for item in v.iter()? {
        out.push(extract_float_strict::<f64>(&item?)?);
    }
    Ok(out)
}

pub fn extract_finite_f64_tuple3_vec(v: &Bound<'_, PyAny>) -> PyResult<Vec<(f64, f64, f64)>> {
    let mut out = Vec::with_capacity(v.len().unwrap_or(0));
    for item in v.iter()? {
        out.push(extract_finite_f64_tuple3(&item?)?);
    }
    Ok(out)
}

pub fn extract_finite_f64_array4_vec(v: &Bound<'_, PyAny>) -> PyResult<Vec<[f64; 4]>> {
    let mut out = Vec::with_capacity(v.len().unwrap_or(0));
    for item in v.iter()? {
        let (a, b, c, d) = extract_finite_f64_tuple4(&item?)?;
        out.push([a, b, c, d]);
    }
    Ok(out)
}

pub fn extract_i16_array4_vec(v: &Bound<'_, PyAny>) -> PyResult<Vec<[i16; 4]>> {
    let mut out = Vec::with_capacity(v.len().unwrap_or(0));
    for item in v.iter()? {
        let [a, b, c, d]: [Bound<'_, PyAny>; 4] = item?.extract()?;
        out.push([
            extract_int_strict::<i16>(&a)?,
            extract_int_strict::<i16>(&b)?,
            extract_int_strict::<i16>(&c)?,
            extract_int_strict::<i16>(&d)?,
        ]);
    }
    Ok(out)
}

pub fn extract_route_candidates(
    v: &Bound<'_, PyAny>,
) -> PyResult<Vec<(usize, f64, bool, f64)>> {
    let mut out = Vec::with_capacity(v.len().unwrap_or(0));
    for item in v.iter()? {
        let [idx, a, ok, b]: [Bound<'_, PyAny>; 4] = item?.extract()?;
        out.push((
            extract_int_strict::<usize>(&idx)?,
            extract_finite_f64_strict(&a)?,
            ok.extract::<bool>()?,
            extract_finite_f64_strict(&b)?,
        ));
    }
    Ok(out)
}

#[inline]
pub fn expect_16_bytes<'a>(bytes: &'a [u8], label: &str) -> PyResult<&'a [u8; 16]> {
    bytes
        .try_into()
        .map_err(|_| PyValueError::new_err(format!("{label} must be 16 bytes")))
}

pub fn init_engine_from_json<C, T, P, B>(py: Python<'_>, parse: P, build: B) -> PyResult<T>
where
    C: Send,
    T: Send,
    P: FnOnce() -> Result<C, String> + Send,
    B: FnOnce(C) -> Result<T, String> + Send,
{
    enum InitErr {
        InvalidJson(String),
        Init(String),
    }
    py.allow_threads(|| {
        let cfg = parse().map_err(InitErr::InvalidJson)?;
        build(cfg).map_err(InitErr::Init)
    })
    .map_err(|e| match e {
        InitErr::InvalidJson(msg) => PyValueError::new_err(msg),
        InitErr::Init(msg) => PyRuntimeError::new_err(msg),
    })
}

pub const FNV1A64_INIT: u64 = 0xcbf29ce484222325;

#[inline]
pub fn fnv1a64_update(mut h: u64, bytes: &[u8]) -> u64 {
    for &b in bytes {
        h ^= u64::from(b);
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}
