//! Just enough JSON: reading a description as Python's
//! json.load reads it (ints and floats kept apart, an object's keys in
//! order), and writing as json.dumps(..., indent=2) writes.

use crate::errors::{uncaught, Result};
use crate::py;

#[derive(Clone, Debug, PartialEq)]
pub enum Json {
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    Str(String),
    Arr(Vec<Json>),
    /// keys in order; a repeated key keeps its first place and its last value, as a dict does
    Obj(Vec<(String, Json)>),
}

impl Json {
    pub fn get(&self, key: &str) -> Option<&Json> {
        match self {
            Json::Obj(items) => items.iter().find(|(k, _)| k == key).map(|(_, v)| v),
            _ => None,
        }
    }

    /// Python's truth value.
    pub fn truthy(&self) -> bool {
        match self {
            Json::Null => false,
            Json::Bool(b) => *b,
            Json::Int(i) => *i != 0,
            Json::Float(x) => *x != 0.0,
            Json::Str(s) => !s.is_empty(),
            Json::Arr(a) => !a.is_empty(),
            Json::Obj(o) => !o.is_empty(),
        }
    }
}

struct Parser<'a> {
    s: &'a [u8],
    i: usize,
}

impl Parser<'_> {
    /// json.JSONDecodeError's message: where, as a line, a column and a
    /// character index.
    fn bad<T>(&self, what: &str, at: usize) -> Result<T> {
        let before = String::from_utf8_lossy(&self.s[..at.min(self.s.len())]).into_owned();
        let pos = before.chars().count();
        let line = before.matches('\n').count() + 1;
        let col = match before.rfind('\n') {
            Some(k) => before[k + 1..].chars().count() + 1,
            None => pos + 1,
        };
        uncaught("json.decoder.JSONDecodeError", format!("{what}: line {line} column {col} (char {pos})"))
    }

    fn ws(&mut self) {
        while self.i < self.s.len() && matches!(self.s[self.i], b' ' | b'\t' | b'\n' | b'\r') {
            self.i += 1;
        }
    }

    fn value(&mut self) -> Result<Json> {
        self.ws();
        let Some(&c) = self.s.get(self.i) else { return self.bad("Expecting value", self.i) };
        match c {
            b'{' => {
                self.i += 1;
                let mut items: Vec<(String, Json)> = Vec::new();
                self.ws();
                if self.s.get(self.i) == Some(&b'}') {
                    self.i += 1;
                    return Ok(Json::Obj(items));
                }
                loop {
                    self.ws();
                    if self.s.get(self.i) != Some(&b'"') {
                        return self.bad("Expecting property name enclosed in double quotes", self.i);
                    }
                    let k = self.string()?;
                    self.ws();
                    if self.s.get(self.i) != Some(&b':') {
                        return self.bad("Expecting ':' delimiter", self.i);
                    }
                    self.i += 1;
                    let v = self.value()?;
                    match items.iter_mut().find(|(key, _)| *key == k) {
                        Some(item) => item.1 = v,
                        None => items.push((k, v)),
                    }
                    self.ws();
                    match self.s.get(self.i) {
                        Some(b',') => self.i += 1,
                        Some(b'}') => {
                            self.i += 1;
                            return Ok(Json::Obj(items));
                        }
                        _ => return self.bad("Expecting ',' delimiter", self.i),
                    }
                }
            }
            b'[' => {
                self.i += 1;
                let mut items = Vec::new();
                self.ws();
                if self.s.get(self.i) == Some(&b']') {
                    self.i += 1;
                    return Ok(Json::Arr(items));
                }
                loop {
                    items.push(self.value()?);
                    self.ws();
                    match self.s.get(self.i) {
                        Some(b',') => self.i += 1,
                        Some(b']') => {
                            self.i += 1;
                            return Ok(Json::Arr(items));
                        }
                        _ => return self.bad("Expecting ',' delimiter", self.i),
                    }
                }
            }
            b'"' => Ok(Json::Str(self.string()?)),
            b't' if self.s[self.i..].starts_with(b"true") => {
                self.i += 4;
                Ok(Json::Bool(true))
            }
            b'f' if self.s[self.i..].starts_with(b"false") => {
                self.i += 5;
                Ok(Json::Bool(false))
            }
            b'n' if self.s[self.i..].starts_with(b"null") => {
                self.i += 4;
                Ok(Json::Null)
            }
            // (Python's json reads these too)
            b'N' if self.s[self.i..].starts_with(b"NaN") => {
                self.i += 3;
                Ok(Json::Float(f64::NAN))
            }
            b'I' if self.s[self.i..].starts_with(b"Infinity") => {
                self.i += 8;
                Ok(Json::Float(f64::INFINITY))
            }
            b'-' if self.s[self.i..].starts_with(b"-Infinity") => {
                self.i += 9;
                Ok(Json::Float(f64::NEG_INFINITY))
            }
            b'-' | b'0'..=b'9' => {
                let start = self.i;
                let mut float = false;
                while let Some(&c) = self.s.get(self.i) {
                    match c {
                        b'0'..=b'9' | b'-' | b'+' => {}
                        b'.' | b'e' | b'E' => float = true,
                        _ => break,
                    }
                    self.i += 1;
                }
                let text = std::str::from_utf8(&self.s[start..self.i]).unwrap();
                if float {
                    match text.parse::<f64>() {
                        Ok(x) => Ok(Json::Float(x)),
                        Err(_) => self.bad("Expecting value", start),
                    }
                } else {
                    match text.parse::<i64>() {
                        Ok(x) => Ok(Json::Int(x)),
                        Err(_) => self.bad("Expecting value", start),
                    }
                }
            }
            _ => self.bad("Expecting value", self.i),
        }
    }

    fn string(&mut self) -> Result<String> {
        let start = self.i;
        self.i += 1;
        let mut out: Vec<u16> = Vec::new();
        let mut text = String::new();
        loop {
            let Some(&c) = self.s.get(self.i) else { return self.bad("Unterminated string starting at", start) };
            match c {
                b'"' => {
                    self.i += 1;
                    if !out.is_empty() {
                        text.push_str(&String::from_utf16_lossy(&out));
                    }
                    return Ok(text);
                }
                b'\\' => {
                    let e = self.s.get(self.i + 1).copied();
                    self.i += 2;
                    let ch = match e {
                        Some(b'"') => '"',
                        Some(b'\\') => '\\',
                        Some(b'/') => '/',
                        Some(b'b') => '\u{8}',
                        Some(b'f') => '\u{c}',
                        Some(b'n') => '\n',
                        Some(b'r') => '\r',
                        Some(b't') => '\t',
                        Some(b'u') => {
                            let hex = self.s.get(self.i..self.i + 4).and_then(|h| std::str::from_utf8(h).ok());
                            let Some(v) = hex.and_then(|h| u16::from_str_radix(h, 16).ok()) else {
                                return self.bad("Invalid \\uXXXX escape", self.i - 1);
                            };
                            self.i += 4;
                            out.push(v);
                            continue;
                        }
                        _ => return self.bad("Invalid \\escape", self.i - 2),
                    };
                    if !out.is_empty() {
                        text.push_str(&String::from_utf16_lossy(&out));
                        out.clear();
                    }
                    text.push(ch);
                }
                _ => {
                    if !out.is_empty() {
                        text.push_str(&String::from_utf16_lossy(&out));
                        out.clear();
                    }
                    let rest = std::str::from_utf8(&self.s[self.i..]).unwrap_or("");
                    let ch = rest.chars().next().unwrap_or('\u{fffd}');
                    text.push(ch);
                    self.i += ch.len_utf8().max(1);
                }
            }
        }
    }
}

pub fn parse(text: &str) -> Result<Json> {
    let mut p = Parser { s: text.as_bytes(), i: 0 };
    let v = p.value()?;
    p.ws();
    if p.i != p.s.len() {
        return p.bad("Extra data", p.i);
    }
    Ok(v)
}

/// A str as json.dumps writes it: with ensure_ascii, every character
/// outside ' '..'~' as \uXXXX; without, only the control characters.
fn quote_as(s: &str, ascii: bool, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 || (ascii && (c as u32) > 0x7E) => {
                let mut buf = [0u16; 2];
                for u in c.encode_utf16(&mut buf) {
                    out.push_str(&format!("\\u{:04x}", u));
                }
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

/// json.dumps(value, indent=2)
pub fn dumps(v: &Json) -> String {
    let mut out = String::new();
    write(v, 0, true, &mut out);
    out
}

/// json.dumps(value, indent=2, ensure_ascii=False)
pub fn dumps_unicode(v: &Json) -> String {
    let mut out = String::new();
    write(v, 0, false, &mut out);
    out
}

fn write(v: &Json, depth: usize, ascii: bool, out: &mut String) {
    let pad = |d: usize| "  ".repeat(d);
    match v {
        Json::Null => out.push_str("null"),
        Json::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Json::Int(i) => out.push_str(&i.to_string()),
        Json::Float(x) if x.is_nan() => out.push_str("NaN"),
        Json::Float(x) if x.is_infinite() => out.push_str(if *x > 0.0 { "Infinity" } else { "-Infinity" }),
        Json::Float(x) => out.push_str(&py::float_repr(*x)),
        Json::Str(s) => quote_as(s, ascii, out),
        Json::Arr(a) if a.is_empty() => out.push_str("[]"),
        Json::Obj(o) if o.is_empty() => out.push_str("{}"),
        Json::Arr(a) => {
            out.push_str("[\n");
            for (k, x) in a.iter().enumerate() {
                out.push_str(&pad(depth + 1));
                write(x, depth + 1, ascii, out);
                out.push_str(if k + 1 < a.len() { ",\n" } else { "\n" });
            }
            out.push_str(&pad(depth));
            out.push(']');
        }
        Json::Obj(o) => {
            out.push_str("{\n");
            for (k, (key, x)) in o.iter().enumerate() {
                out.push_str(&pad(depth + 1));
                quote_as(key, ascii, out);
                out.push_str(": ");
                write(x, depth + 1, ascii, out);
                out.push_str(if k + 1 < o.len() { ",\n" } else { "\n" });
            }
            out.push_str(&pad(depth));
            out.push('}');
        }
    }
}

/// repr() of the Python value json.load makes of `v`.
pub fn py_repr(v: &Json) -> String {
    match v {
        Json::Null => "None".into(),
        Json::Bool(b) => (if *b { "True" } else { "False" }).into(),
        Json::Int(i) => i.to_string(),
        Json::Float(x) => py::float_repr(*x),
        Json::Str(s) => py::repr_str(s),
        Json::Arr(a) => format!("[{}]", a.iter().map(py_repr).collect::<Vec<_>>().join(", ")),
        Json::Obj(o) => format!("{{{}}}", o.iter().map(|(k, v)| format!("{}: {}", py::repr_str(k), py_repr(v)))
            .collect::<Vec<_>>().join(", ")),
    }
}

/// str() of the Python value json.load makes of `v`.
pub fn py_str(v: &Json) -> String {
    match v {
        Json::Str(s) => s.clone(),
        v => py_repr(v),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_and_writes() {
        let v = parse(r#"{"a": [1, 2.5, -3e2, null, true], "b": "x\u00e9\n", "a": {}}"#).unwrap();
        assert_eq!(v.get("a"), Some(&Json::Obj(vec![])));
        assert_eq!(v.get("b"), Some(&Json::Str("xé\n".into())));
        let w = parse(r#"{"k": [1, 2.5, "é"], "e": []}"#).unwrap();
        assert_eq!(dumps(&w), "{\n  \"k\": [\n    1,\n    2.5,\n    \"\\u00e9\"\n  ],\n  \"e\": []\n}");
    }
}
