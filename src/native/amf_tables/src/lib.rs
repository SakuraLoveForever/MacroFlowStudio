#[cfg(test)]
mod tests {
    use super::*;

    // Hand-encoded AMF3 dynamic root, one table holding mixed scalar/collection values.
    #[test]
    fn scalar_and_collection_projection() {
        let data = [10,11,1,3,b't',9,11,1,4,255,255,255,255,3,6,7,228,184,173,9,1,1,10,1,1,1];
        assert_eq!(extract(&data, &["t".into()]).unwrap(), "{\"t\":[-1,true,\"中\",[],{}]}");
    }

    #[test]
    fn missing_table_is_omitted() {
        assert_eq!(extract(&[10,11,1,1], &["absent".into()]).unwrap(), "{}");
    }

    #[test]
    fn rejects_truncated_and_invalid() {
        for data in [&[10,11,1,3,b't',6,9,b'x'][..], &[255][..], &[10,11,1,1,0][..]] {
            assert!(extract(data, &["t".into()]).is_err());
        }
    }
}

#[cfg(test)]
mod reference_tests {
    use super::*;
    #[test]
    fn shared_objects_traits_and_strings_keep_values() {
        let data = [10,11,1,3,b't',9,7,1,10,1,3,b'x',6,3,b'z',1,10,4,10,1,2,6,4,1,1];
        assert_eq!(extract(&data, &["t".into()]).unwrap(), "{\"t\":[{\"x\":\"z\"},{\"x\":\"z\"},{\"x\":\"z\"}]}");
    }
    #[test]
    fn mixed_array_keeps_associative_and_dense_entries() {
        let data = [10,11,1,3,b't',9,3,3,b'k',4,7,1,4,8,1];
        assert_eq!(extract(&data, &["t".into()]).unwrap(), "{\"t\":{\"k\":7,\"0\":8}}");
    }
    #[test]
    fn rejects_cycles_and_unknown_json_values() {
        let cases: &[&[u8]] = &[
            &[10,11,1,3,b't',10,0,1],
            &[10,11,1,3,b't',0,1],
            &[10,11,1,3,b't',12,3,42,1],
            &[10,11,1,3,b't',5,127,248,0,0,0,0,0,0,1],
            &[10,11,1,3,b't',10,126,1],
        ];
        for data in cases { assert!(extract(data, &["t".into()]).is_err()); }
    }
}


use flash_lso::{amf3::read::AMF3Decoder, types::{Element, ObjectId, Value}};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};
use serde::{Serialize, Serializer, ser::{Error, SerializeMap, SerializeSeq}};
use std::collections::HashMap;

type Objects<'a> = HashMap<ObjectId, &'a Value>;

fn index_objects<'a>(value: &'a Value, objects: &mut Objects<'a>) {
    match value {
        Value::Object { id, data } => {
            objects.insert(*id, value);
            for element in &data.elements { index_objects(&element.value, objects); }
        }
        Value::StrictArray { id, values } => {
            objects.insert(*id, value);
            for child in values { index_objects(child, objects); }
        }
        Value::ECMAArray { id, data } => {
            objects.insert(*id, value);
            for element in &data.elements { index_objects(&element.value, objects); }
            for child in &data.dense { index_objects(child, objects); }
        }
        _ => {}
    }
}

struct JsonValue<'a, 'b> {
    value: &'a Value,
    objects: &'b Objects<'a>,
    ancestors: &'b [ObjectId],
}

impl Serialize for JsonValue<'_, '_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut value = self.value;
        if let Value::Amf3ObjectReference(id) = value {
            value = self.objects.get(id).ok_or_else(|| S::Error::custom("invalid AMF object reference"))?;
        }
        let id = match value {
            Value::Object { id, .. } | Value::StrictArray { id, .. } | Value::ECMAArray { id, .. } => Some(*id),
            _ => None,
        };
        let mut ancestors = self.ancestors.to_vec();
        if let Some(id) = id {
            if ancestors.contains(&id) { return Err(S::Error::custom("cyclic AMF value has no JSON representation")); }
            ancestors.push(id);
        }
        let wrap = |child| JsonValue { value: child, objects: self.objects, ancestors: &ancestors };
        match value {
            Value::Integer(number) => serializer.serialize_i32(*number),
            Value::Number(number) if number.is_finite() => serializer.serialize_f64(*number),
            Value::Bool(boolean) => serializer.serialize_bool(*boolean),
            Value::String(string) => serializer.serialize_str(string),
            Value::Null => serializer.serialize_none(),
            Value::StrictArray { values, .. } => {
                let mut sequence = serializer.serialize_seq(Some(values.len()))?;
                for child in values { sequence.serialize_element(&wrap(child))?; }
                sequence.end()
            }
            Value::Object { data, .. } => {
                if data.class_definition.as_ref().is_some_and(|class| !class.name.is_empty()) {
                    return Err(S::Error::custom("typed AMF object has no plain JSON representation"));
                }
                serialize_entries(&data.elements, &[], self.objects, &ancestors, serializer)
            }
            Value::ECMAArray { data, .. } => serialize_entries(&data.elements, &data.dense, self.objects, &ancestors, serializer),
            _ => Err(S::Error::custom("AMF value has no supported JSON representation")),
        }
    }
}

fn serialize_entries<S: Serializer>(entries: &[Element], dense: &[Value], objects: &Objects<'_>, ancestors: &[ObjectId], serializer: S) -> Result<S::Ok, S::Error> {
    let mut map = serializer.serialize_map(Some(entries.len() + dense.len()))?;
    for element in entries {
        map.serialize_entry(&element.name, &JsonValue { value: &element.value, objects, ancestors })?;
    }
    for (index, child) in dense.iter().enumerate() {
        map.serialize_entry(&index.to_string(), &JsonValue { value: child, objects, ancestors })?;
    }
    map.end()
}

struct Tables<'a, 'b> { root: &'a [Element], names: &'b [String], objects: &'b Objects<'a> }
impl Serialize for Tables<'_, '_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut map = serializer.serialize_map(None)?;
        // Match Python's explicit TABLES projection order; retain table row order.
        for name in self.names {
            if let Some(element) = self.root.iter().find(|entry| &entry.name == name) {
                map.serialize_entry(name, &JsonValue { value: &element.value, objects: self.objects, ancestors: &[] })?;
            }
        }
        map.end()
    }
}

fn extract(data: &[u8], names: &[String]) -> Result<String, String> {
    let mut decoder = AMF3Decoder::default();
    let (rest, value) = decoder.parse_single_element(data).map_err(|_| "invalid or truncated AMF3 input")?;
    if !rest.is_empty() { return Err("trailing bytes after AMF3 value".into()); }
    drop(decoder);
    let Value::Object { data, .. } = &value else { return Err("AMF3 root must be an object".into()); };
    if data.class_definition.as_ref().is_some_and(|class| !class.name.is_empty()) {
        return Err("typed AMF root has no plain JSON representation".into());
    }
    let mut objects = HashMap::new();
    index_objects(&value, &mut objects);
    serde_json::to_string(&Tables { root: &data.elements, names, objects: &objects }).map_err(|error| error.to_string())
}

#[pyfunction]
fn extract_tables(py: Python<'_>, payload: &Bound<'_, PyBytes>, names: Vec<String>) -> PyResult<String> {
    let data = payload.as_bytes();
    py.detach(|| extract(data, &names)).map_err(PyValueError::new_err)
}

#[pymodule]
fn _macroflow_amf(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(extract_tables, module)?)
}

#[cfg(test)]
mod root_contract_tests {
    use super::*;
    #[test]
    fn typed_root_is_not_plain_json() {
        assert!(extract(&[10,3,3,b'T'], &["t".into()]).is_err());
    }
    #[test]
    fn anonymous_sealed_fields_and_null_keep_values() {
        assert_eq!(extract(&[10,19,1,3,b't',1], &["t".into()]).unwrap(), "{\"t\":null}");
    }
    #[test]
    fn integer_extremes_stay_signed_integers() {
        assert_eq!(extract(&[10,11,1,3,b't',9,5,1,4,192,128,128,0,4,191,255,255,255,1], &["t".into()]).unwrap(), "{\"t\":[-268435456,268435455]}");
    }
}


