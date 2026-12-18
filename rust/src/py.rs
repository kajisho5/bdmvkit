//! What the port needs of Python's own behaviour: round() (half to even),
//! repr() of a str and of a float, and struct.pack's range checks.

use crate::errors::{uncaught, Result};

/// Python's round(x) for a float: the nearest integer, halves to even.
pub fn round(x: f64) -> i64 {
    x.round_ties_even() as i64
}

/// str() of an int or a float that Python holds as one or the other: the
/// frame lengths of ps._FRAME are ints but for 3753.75 and 1501.5.
pub fn num(x: f64) -> String {
    if x.fract() == 0.0 && x.abs() < 1e16 {
        format!("{}", x as i64)
    } else {
        format!("{x}")
    }
}

fn printable(c: char) -> bool {
    let u = c as u32;
    !(u < 0x20
        || (0x7F..=0xA0).contains(&u)
        || u == 0xAD
        || u == 0x1680
        || (0x2000..=0x200F).contains(&u)
        || (0x2028..=0x202F).contains(&u)
        || (0x205F..=0x2064).contains(&u)
        || u == 0x3000
        || u == 0xFEFF
        || (0xD800..=0xF8FF).contains(&u))
}

/// repr() of a str (the printable test covers the characters that matter
/// here: ASCII, Latin-1 and the common separators and format characters).
pub fn repr_str(s: &str) -> String {
    let quote = if s.contains('\'') && !s.contains('"') { '"' } else { '\'' };
    let mut out = String::new();
    out.push(quote);
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\t' => out.push_str("\\t"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c if printable(c) => out.push(c),
            c if (c as u32) < 0x100 => out.push_str(&format!("\\x{:02x}", c as u32)),
            c if (c as u32) < 0x10000 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push_str(&format!("\\U{:08x}", c as u32)),
        }
    }
    out.push(quote);
    out
}

/// struct.pack_into(">I", buf, at, v)
pub fn put_u32(buf: &mut [u8], at: usize, v: i64) -> Result<()> {
    if !(0..=0xFFFF_FFFF).contains(&v) {
        return uncaught("struct.error", "'I' format requires 0 <= number <= 4294967295");
    }
    buf[at..at + 4].copy_from_slice(&(v as u32).to_be_bytes());
    Ok(())
}

/// struct.pack_into(">H", buf, at, v)
pub fn put_u16(buf: &mut [u8], at: usize, v: i64) -> Result<()> {
    if !(0..=0xFFFF).contains(&v) {
        return uncaught("struct.error", "'H' format requires 0 <= number <= 65535");
    }
    buf[at..at + 2].copy_from_slice(&(v as u16).to_be_bytes());
    Ok(())
}

/// struct.pack_into(">B", buf, at, v)
pub fn put_u8(buf: &mut [u8], at: usize, v: i64) -> Result<()> {
    if !(0..=0xFF).contains(&v) {
        return uncaught("struct.error", "'B' format requires 0 <= number <= 255");
    }
    buf[at] = v as u8;
    Ok(())
}

/// struct.pack(">I", v)
pub fn u32_be(v: i64) -> Result<[u8; 4]> {
    let mut b = [0; 4];
    put_u32(&mut b, 0, v)?;
    Ok(b)
}

/// struct.pack(">H", v)
pub fn u16_be(v: i64) -> Result<[u8; 2]> {
    let mut b = [0; 2];
    put_u16(&mut b, 0, v)?;
    Ok(b)
}

/// bytes((v,)): a byte from an int
pub fn byte(v: i64) -> Result<u8> {
    if !(0..=0xFF).contains(&v) {
        return uncaught("ValueError", "bytes must be in range(0, 256)");
    }
    Ok(v as u8)
}


/// A number as Python holds it after json.load or argparse: an int or a
/// float (their str() differs: "1" and "1.0").
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Num {
    Int(i64),
    Float(f64),
}

impl Num {
    pub fn f(self) -> f64 {
        match self {
            Num::Int(i) => i as f64,
            Num::Float(x) => x,
        }
    }
}

impl std::fmt::Display for Num {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Num::Int(i) => write!(f, "{i}"),
            Num::Float(x) => write!(f, "{}", float_repr(*x)),
        }
    }
}

/// repr() of a float: the shortest digits that read back the same, in
/// fixed notation from 1e-4 up to 1e16, in exponent notation outside.
pub fn float_repr(x: f64) -> String {
    if x.is_nan() {
        return "nan".into();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf".into() } else { "-inf".into() };
    }
    let sci = format!("{:e}", x.abs());
    let (mant, exp) = sci.split_once('e').unwrap();
    let exp: i32 = exp.parse().unwrap();
    let digits: String = mant.chars().filter(|c| *c != '.').collect();
    let sign = if x.is_sign_negative() { "-" } else { "" };
    let body = if (-4..16).contains(&exp) {
        if exp >= 0 {
            let e = exp as usize;
            if digits.len() <= e + 1 {
                format!("{digits}{}.0", "0".repeat(e + 1 - digits.len()))
            } else {
                format!("{}.{}", &digits[..e + 1], &digits[e + 1..])
            }
        } else {
            format!("0.{}{digits}", "0".repeat((-exp - 1) as usize))
        }
    } else {
        let tail = if digits.len() > 1 { format!(".{}", &digits[1..]) } else { String::new() };
        format!("{}{tail}e{}{:02}", &digits[..1], if exp < 0 { '-' } else { '+' }, exp.abs())
    };
    format!("{sign}{body}")
}

/// a // b, Python's floor division of integers.
pub fn floordiv(a: i64, b: i64) -> Result<i64> {
    if b == 0 {
        return uncaught("ZeroDivisionError", "integer division or modulo by zero");
    }
    let q = a / b;
    Ok(if a % b != 0 && ((a < 0) != (b < 0)) { q - 1 } else { q })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn float_reprs() {
        for (x, want) in [(1.0, "1.0"), (-0.5, "-0.5"), (1e-5, "1e-05"), (1.5e-5, "1.5e-05"), (1e16, "1e+16"),
                          (123456789012345.6, "123456789012345.6"), (0.0001, "0.0001"), (2.5e100, "2.5e+100"), (-0.0, "-0.0")] {
            assert_eq!(float_repr(x), want);
        }
        assert_eq!(floordiv(-90000, 7).unwrap(), -12858);
        assert_eq!(floordiv(90000, -7).unwrap(), -12858);
        assert_eq!(-floordiv(-90000, 3003).unwrap(), 30);
    }

    #[test]
    fn rounds_half_to_even() {
        assert_eq!(round(0.5), 0);
        assert_eq!(round(1.5), 2);
        assert_eq!(round(2.5), 2);
        assert_eq!(round(-0.5), 0);
        assert_eq!(round(2.4999), 2);
    }

    #[test]
    fn repr_like_python() {
        assert_eq!(repr_str("en"), "'en'");
        assert_eq!(repr_str("it's"), "\"it's\"");
        assert_eq!(repr_str("a\tb\\"), "'a\\tb\\\\'");
        assert_eq!(repr_str("\u{7f}é"), "'\\x7fé'");
    }

    #[test]
    fn struct_ranges() {
        let mut b = [0u8; 4];
        assert!(put_u32(&mut b, 0, -1).is_err());
        assert!(put_u16(&mut b, 0, 65536).is_err());
        put_u16(&mut b, 1, 0x1234).unwrap();
        assert_eq!(b, [0, 0x12, 0x34, 0]);
    }
}

/// struct.pack(">B", v)
pub fn u8_of(v: i64) -> Result<u8> {
    if !(0..=0xFF).contains(&v) {
        return uncaught("struct.error", "'B' format requires 0 <= number <= 255");
    }
    Ok(v as u8)
}

/// int(text) of a str, as Python reads it in base 10 (a sign, underscores
/// between digits, white space around), or the ValueError it raises.
pub fn int_of(text: &str) -> Result<i64> {
    match parse_int(text) {
        Some(v) => Ok(v),
        None => uncaught("ValueError", format!("invalid literal for int() with base 10: {}", repr_str(text))),
    }
}

pub fn parse_int(text: &str) -> Option<i64> {
    let t = strip(text);
    let (neg, digits) = match t.chars().next() {
        Some('-') => (true, &t[1..]),
        Some('+') => (false, &t[1..]),
        _ => (false, t),
    };
    if digits.is_empty() || digits.starts_with('_') || digits.ends_with('_') || digits.contains("__") {
        return None;
    }
    let mut clean = String::new();
    for c in digits.chars().filter(|c| *c != '_') {
        clean.push(char::from_digit(digit(c)?, 10).unwrap());
    }
    let v: i64 = clean.parse().ok()?;
    Some(if neg { -v } else { v })
}

/// The first code point of each run of ten decimal digits (Unicode
/// category Nd), which Python's int(), float() and the regular expression
/// \d take as digits.
const DIGIT_ZEROS: [u32; 68] = [
    0x30, 0x660, 0x6f0, 0x7c0, 0x966, 0x9e6, 0xa66, 0xae6, 0xb66, 0xbe6, 0xc66, 0xce6, 0xd66, 0xde6, 0xe50, 0xed0,
    0xf20, 0x1040, 0x1090, 0x17e0, 0x1810, 0x1946, 0x19d0, 0x1a80, 0x1a90, 0x1b50, 0x1bb0, 0x1c40, 0x1c50, 0xa620,
    0xa8d0, 0xa900, 0xa9d0, 0xa9f0, 0xaa50, 0xabf0, 0xff10, 0x104a0, 0x10d30, 0x11066, 0x110f0, 0x11136, 0x111d0,
    0x112f0, 0x11450, 0x114d0, 0x11650, 0x116c0, 0x11730, 0x118e0, 0x11950, 0x11c50, 0x11d50, 0x11da0, 0x11f50,
    0x16a60, 0x16ac0, 0x16b50, 0x1d7ce, 0x1d7d8, 0x1d7e2, 0x1d7ec, 0x1d7f6, 0x1e140, 0x1e2f0, 0x1e4f0, 0x1e950,
    0x1fbf0,
];

/// The value of a decimal digit (\d), or None.
pub fn digit(c: char) -> Option<u32> {
    let u = c as u32;
    if c.is_ascii_digit() {
        return Some(u - 0x30);
    }
    DIGIT_ZEROS.iter().find(|&&z| (z..z + 10).contains(&u)).map(|z| u - z)
}

/// str.isspace() of one character (and the regular expression \s).
pub fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\x1c'..='\x1f').contains(&c)
}

/// str.strip()
pub fn strip(s: &str) -> &str {
    s.trim_matches(is_space)
}

/// str.splitlines(): lines split at \n, \r, \r\n, \v, \f, \x1c-\x1e,
/// \x85, U+2028 and U+2029.
pub fn splitlines(s: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0;
    let mut it = s.char_indices().peekable();
    while let Some((i, c)) = it.next() {
        if matches!(c, '\n' | '\r' | '\x0b' | '\x0c' | '\x1c' | '\x1d' | '\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}') {
            out.push(&s[start..i]);
            let mut end = i + c.len_utf8();
            if c == '\r' {
                if let Some((_, '\n')) = it.peek() {
                    it.next();
                    end += 1;
                }
            }
            start = end;
        }
    }
    if start < s.len() {
        out.push(&s[start..]);
    }
    out
}

/// float(text) of a str: white space around, a sign, digits (any decimal
/// digits, underscores between them), a point, an exponent; or inf,
/// infinity, nan in any case. None where Python raises ValueError.
pub fn parse_float(text: &str) -> Option<f64> {
    let t = strip(text);
    let (neg, body) = match t.chars().next() {
        Some('-') => (true, &t[1..]),
        Some('+') => (false, &t[1..]),
        _ => (false, t),
    };
    let lower = body.to_ascii_lowercase();
    let v = if lower == "inf" || lower == "infinity" {
        f64::INFINITY
    } else if lower == "nan" {
        f64::NAN
    } else {
        // digits [. digits] [e [sign] digits], each run of digits with
        // single underscores between digits
        let chars: Vec<char> = body.chars().collect();
        let mut clean = String::new();
        let mut i = 0;
        let run = |i: &mut usize, clean: &mut String| -> Option<usize> {
            let mut n = 0;
            while *i < chars.len() {
                let c = chars[*i];
                if let Some(d) = digit(c) {
                    clean.push(char::from_digit(d, 10).unwrap());
                    n += 1;
                    *i += 1;
                } else if c == '_' && n > 0 && *i + 1 < chars.len() && digit(chars[*i + 1]).is_some() {
                    *i += 1;
                } else {
                    break;
                }
            }
            Some(n)
        };
        let whole = run(&mut i, &mut clean)?;
        let mut frac = 0;
        if i < chars.len() && chars[i] == '.' {
            clean.push('.');
            i += 1;
            frac = run(&mut i, &mut clean)?;
        }
        if whole + frac == 0 {
            return None;
        }
        if i < chars.len() && (chars[i] == 'e' || chars[i] == 'E') {
            clean.push('e');
            i += 1;
            if i < chars.len() && (chars[i] == '+' || chars[i] == '-') {
                clean.push(chars[i]);
                i += 1;
            }
            if run(&mut i, &mut clean)? == 0 {
                return None;
            }
        }
        if i != chars.len() {
            return None;
        }
        clean.parse::<f64>().ok()?
    };
    Some(if neg { -v } else { v })
}

/// repr() of a float as an f-string's {x:.Nf} would not give it: Python's
/// round(x, n) for a float (the exact value rounded to n decimals, halves
/// to even, read back as the nearest float).
pub fn round_to(x: f64, n: u32) -> f64 {
    if !x.is_finite() || x == 0.0 {
        return x;
    }
    let bits = x.abs().to_bits();
    let (e, m) = ((bits >> 52) as i64, bits & ((1 << 52) - 1));
    let (mant, exp) = if e == 0 { (m, -1074) } else { (m | 1 << 52, e - 1075) };
    if exp >= 0 {
        return x; // an integer already
    }
    let k = -exp;
    let q = if k >= 120 {
        0u128 // far below 10^-n / 2: rounds to 0
    } else {
        let p = mant as u128 * 10u128.pow(n);
        let (q, r) = (p >> k, p & ((1u128 << k) - 1));
        let half = 1u128 << (k - 1);
        if r > half || (r == half && q & 1 == 1) { q + 1 } else { q }
    };
    let v: f64 = format!("{q}e-{n}").parse().unwrap();
    if x < 0.0 { -v } else { v }
}

/// sum() of floats as Python 3.12 and later add them (Neumaier's
/// compensated sum; 3.11 adds them one by one, which gives the same where
/// the sums are exact).
pub fn fsum(xs: impl IntoIterator<Item = f64>) -> f64 {
    let (mut s, mut c) = (0.0f64, 0.0f64);
    for x in xs {
        let t = s + x;
        if s.abs() >= x.abs() {
            c += (s - t) + x;
        } else {
            c += (x - t) + s;
        }
        s = t;
    }
    if c != 0.0 && c.is_finite() { s + c } else { s }
}

/// The bounds of seq[start:stop] (step 1) in a sequence of `len` items:
/// negative bounds count from the end, and both are clamped.
pub fn slice(len: usize, start: i64, stop: i64) -> (usize, usize) {
    let n = len as i64;
    let fix = |v: i64| -> i64 {
        if v < 0 { (v + n).max(0) } else { v.min(n) }
    };
    let (a, b) = (fix(start), fix(stop));
    (a as usize, b.max(a) as usize)
}

/// round(x, 6) of a float: x's exact value rounded to six decimals (halves
/// to even), read back as the nearest float, as CPython does it.
pub fn round6(x: f64) -> f64 {
    round_to(x, 6)
}

/// int(text, 16): white space around, a sign, an optional 0x, underscores
/// between digits; else the ValueError Python raises.
pub fn int16(text: &str) -> Result<i64> {
    let bad = || uncaught("ValueError", format!("invalid literal for int() with base 16: {}", repr_str(text)));
    let t = text.trim_matches(|c: char| c.is_whitespace());
    let (neg, mut digits) = match t.as_bytes().first() {
        Some(b'-') => (true, &t[1..]),
        Some(b'+') => (false, &t[1..]),
        _ => (false, t),
    };
    if digits.len() >= 2 && (digits.starts_with("0x") || digits.starts_with("0X")) {
        digits = &digits[2..];
        if let Some(rest) = digits.strip_prefix('_') {
            digits = rest; // 0x_f is allowed
        }
    }
    if digits.is_empty() || digits.starts_with('_') || digits.ends_with('_') || digits.contains("__") {
        return bad();
    }
    let mut v: i64 = 0;
    for c in digits.chars().filter(|c| *c != '_') {
        match c.to_digit(16) {
            Some(d) if c.is_ascii() => v = v.saturating_mul(16).saturating_add(d as i64),
            _ => return bad(),
        }
    }
    Ok(if neg { -v } else { v })
}

/// bytes.fromhex(text)
pub fn fromhex(text: &str) -> Result<Vec<u8>> {
    let chars: Vec<char> = text.chars().collect();
    let bad = |at: usize| uncaught("ValueError", format!("non-hexadecimal number found in fromhex() arg at position {at}"));
    let mut out = Vec::new();
    let mut i = 0;
    loop {
        while i < chars.len() && matches!(chars[i], ' ' | '\t' | '\n' | '\r' | '\x0b' | '\x0c') {
            i += 1;
        }
        if i >= chars.len() {
            return Ok(out);
        }
        let hi = match chars[i].to_digit(16) { Some(d) if chars[i].is_ascii() => d, _ => return bad(i) };
        let lo = match chars.get(i + 1).and_then(|c| if c.is_ascii() { c.to_digit(16) } else { None }) {
            Some(d) => d,
            None => return bad(i + 1),
        };
        out.push((hi * 16 + lo) as u8);
        i += 2;
    }
}

/// zlib.crc32(data)
pub fn zlib_crc32(data: &[u8]) -> u32 {
    let mut table = [0u32; 256];
    for (n, t) in table.iter_mut().enumerate() {
        let mut c = n as u32;
        for _ in 0..8 {
            c = if c & 1 != 0 { 0xEDB8_8320 ^ (c >> 1) } else { c >> 1 };
        }
        *t = c;
    }
    let mut crc = 0xFFFF_FFFFu32;
    for &b in data {
        crc = table[((crc ^ b as u32) & 0xFF) as usize] ^ (crc >> 8);
    }
    crc ^ 0xFFFF_FFFF
}

#[cfg(test)]
mod more_tests {
    use super::*;

    #[test]
    fn helpers() {
        assert_eq!(round6(0.0078125), 0.007812);
        assert_eq!(round6(1.0000005), 1.000001);
        assert_eq!(round6(2.8000000000000003), 2.8);
        assert!(round6(-0.0000001).is_sign_negative());
        assert_eq!(int16("+f").unwrap(), 15);
        assert_eq!(int16("0xf").unwrap(), 15);
        assert!(int16("0x").is_err());
        assert_eq!(fromhex(" ab cd").unwrap(), vec![0xab, 0xcd]);
        assert!(fromhex("abc").is_err());
        assert_eq!(zlib_crc32(b"123456789"), 0xCBF4_3926);
        assert_eq!(slice(10, -3, 100), (7, 10));
        assert_eq!(slice(10, 5, 2), (5, 5));
    }
}

/// bytes.decode("utf-8"): the text, or Python's UnicodeDecodeError.
pub fn decode_utf8(data: &[u8]) -> Result<&str> {
    match std::str::from_utf8(data) {
        Ok(text) => Ok(text),
        Err(e) => {
            let at = e.valid_up_to();
            let reason = match e.error_len() {
                None if data.len() - at > 1 => {
                    return crate::errors::uncaught("UnicodeDecodeError", format!(
                        "'utf-8' codec can't decode bytes in position {at}-{}: unexpected end of data", data.len() - 1));
                }
                None => "unexpected end of data",
                Some(_) if matches!(data[at], 0x80..=0xC1 | 0xF5..=0xFF) => "invalid start byte",
                Some(_) => "invalid continuation byte",
            };
            crate::errors::uncaught("UnicodeDecodeError",
                                    format!("'utf-8' codec can't decode byte {:#04x} in position {at}: {reason}", data[at]))
        }
    }
}
