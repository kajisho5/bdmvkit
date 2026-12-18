//! Bit rates for a proceedings disc: a day of sessions on one BD-25 or
//! BD-50, each session a title (or a chapter of one title), with a menu
//! entry for each (bdmvkit/plan.py, where the numbers come from).
//!
//! The plan is the JSON Python's json.dumps(plan, indent=2,
//! ensure_ascii=False) prints; sums of floats are added as Python 3.12 and
//! later add them (py::fsum).

use crate::errors::{bdmv, uncaught, Error, Result};
use crate::formats::{MAX_VIDEO_BPS, TS_RATE};
use crate::json::{self, py_repr, py_str, Json};
use crate::py::{self, digit, fsum, is_space, parse_float, repr_str, round_to, splitlines, strip};


pub const BD25: i64 = 25_025_000_000;
pub const BD50: i64 = 50_050_000_000;
pub const RESERVE: f64 = 0.03;
pub const MUX_OVERHEAD: f64 = 1.08;
pub const MAX_TS_BPS: i64 = TS_RATE * 8;
pub const DEFAULT_FLOOR: i64 = 6_000_000;
pub const MAX_TITLES: usize = 999;
pub const MAX_CHAPTERS: usize = 999;

fn capacity(disc: &str) -> Option<i64> {
    match disc {
        "bd25" => Some(BD25),
        "bd50" => Some(BD50),
        _ => None,
    }
}

/// A session of the chapter list.
#[derive(Clone, Debug)]
pub struct Session {
    pub title: String,
    pub start: f64,
    pub end: Option<f64>,
    pub floor: Option<i64>,
}

// -- the time and bit rate patterns, as Python's re reads them -------------------------------

/// A run of decimal digits from `i`: (its text in ASCII, where it ends).
fn digits(c: &[char], i: usize) -> (String, usize) {
    let mut out = String::new();
    let mut j = i;
    while j < c.len() {
        match digit(c[j]) {
            Some(d) => out.push(char::from_digit(d, 10).unwrap()),
            None => break,
        }
        j += 1;
    }
    (out, j)
}

/// `(?:(\d+):)?(\d{1,2}):(\d{2}(?:\.\d+)?)` from `i`: each way it can
/// match, hours first, as (hours, minutes, seconds text, end).
fn times(c: &[char], i: usize) -> Vec<(Option<String>, String, String, usize)> {
    let tail = |h: Option<String>, from: usize| -> Option<(Option<String>, String, String, usize)> {
        let (m, j) = digits(c, from);
        if m.is_empty() || m.len() > 2 || c.get(j) != Some(&':') {
            return None;
        }
        let (s, k) = digits(c, j + 1);
        if s.len() < 2 {
            return None;
        }
        let mut sec: String = s[..2].to_string();
        let mut end = j + 1 + 2;
        if s.len() == 2 && c.get(k) == Some(&'.') {
            let (f, e) = digits(c, k + 1);
            if !f.is_empty() {
                sec = format!("{sec}.{f}");
                end = e;
            }
        }
        Some((h, m, sec, end))
    };
    let mut out = Vec::new();
    let (h, j) = digits(c, i);
    if !h.is_empty() && c.get(j) == Some(&':') {
        out.extend(tail(Some(h), j + 1));
    }
    out.extend(tail(None, i));
    out
}

fn seconds_of(h: &Option<String>, m: &str, s: &str) -> f64 {
    // int(h) * 3600 + int(m) * 60 is an exact int; adding the float seconds
    // makes it a float first
    let m: u128 = m.parse().unwrap();
    let whole = match h.as_deref().map_or(Some(0), |h| h.parse::<u128>().ok()) {
        Some(h) if h < u128::MAX / 7200 => (h * 3600 + m * 60) as f64,
        _ => h.as_deref().unwrap().parse::<f64>().unwrap() * 3600.0 + (m * 60) as f64,
    };
    whole + s.parse::<f64>().unwrap()
}

/// plan._seconds of a str: "H:MM:SS" / "MM:SS" (white space around), else
/// float(text).
fn seconds_text(text: &str) -> Option<f64> {
    let c: Vec<char> = text.chars().collect();
    let mut i = 0;
    while i < c.len() && is_space(c[i]) {
        i += 1;
    }
    for (h, m, s, end) in times(&c, i) {
        if c[end..].iter().all(|x| is_space(*x)) {
            return Some(seconds_of(&h, &m, &s));
        }
    }
    parse_float(text)
}

/// plan._seconds: seconds from a number or "H:MM:SS" / "MM:SS" text.
pub fn seconds(v: &Json) -> Result<f64> {
    let got = match v {
        Json::Int(i) => Some(*i as f64),
        Json::Bool(b) => Some(*b as i64 as f64),
        Json::Float(x) => Some(*x),
        Json::Str(s) => seconds_text(s),
        other => seconds_text(&py_str(other)),
    };
    match got {
        Some(x) => Ok(x),
        None => bdmv(format!("{} is not a time (seconds, or H:MM:SS)", py_repr(v))),
    }
}

/// int() of a float, with Python's errors for infinity and NaN.
fn int_of_float(x: f64) -> Result<i64> {
    if x.is_nan() {
        return uncaught("ValueError", "cannot convert float NaN to integer");
    }
    if x.is_infinite() {
        return uncaught("OverflowError", "cannot convert float infinity to integer");
    }
    Ok(x.trunc() as i64)
}

/// `\s*(\d+(?:\.\d+)?)\s*([kKmM]?)(?:bit/s|bps|b/s)?\s*` over the whole text:
/// the number as text and its multiplier.
fn bps_text(text: &str) -> Option<(String, f64)> {
    let c: Vec<char> = text.chars().collect();
    let mut i = 0;
    while i < c.len() && is_space(c[i]) {
        i += 1;
    }
    let (mut num, j) = digits(&c, i);
    if num.is_empty() {
        return None;
    }
    i = j;
    if c.get(i) == Some(&'.') {
        let (f, e) = digits(&c, i + 1);
        if !f.is_empty() {
            num = format!("{num}.{f}");
            i = e;
        }
    }
    while i < c.len() && is_space(c[i]) {
        i += 1;
    }
    let mut mult = 1.0;
    match c.get(i) {
        Some('k') | Some('K') => {
            mult = 1e3;
            i += 1;
        }
        Some('m') | Some('M') => {
            mult = 1e6;
            i += 1;
        }
        _ => {}
    }
    let rest: String = c[i..].iter().collect();
    for suffix in ["bit/s", "bps", "b/s"] {
        if rest.starts_with(suffix) {
            i += suffix.chars().count();
            break;
        }
    }
    if !c[i..].iter().all(|x| is_space(*x)) {
        return None;
    }
    Some((num, mult))
}

/// plan._bps: bits per second from a number or text such as "6M", "192k".
pub fn bps(v: &Json) -> Result<i64> {
    match v {
        Json::Int(i) => return Ok(*i),
        Json::Bool(b) => return Ok(*b as i64),
        Json::Float(x) => return int_of_float(*x),
        _ => {}
    }
    match bps_text(&py_str(v)) {
        Some((num, mult)) => int_of_float(num.parse::<f64>().unwrap() * mult),
        None => bdmv(format!("{} is not a bit rate (e.g. 6M, 192k)", py_repr(v))),
    }
}

/// A chapter line, `_TIME`: (start in seconds, the title), or None.
fn chapter_line(line: &str) -> Option<(f64, String)> {
    let c: Vec<char> = line.chars().collect();
    let mut i = 0;
    while i < c.len() && is_space(c[i]) {
        i += 1;
    }
    for (h, m, s, end) in times(&c, i) {
        // \s+ [-–—:]? \s* (.*\S) \s*$
        let mut j = end;
        while j < c.len() && is_space(c[j]) {
            j += 1;
        }
        if j == end {
            continue;
        }
        let last = c.iter().rposition(|x| !is_space(*x));
        let Some(last) = last.filter(|l| *l >= j) else { continue };
        let mut from = j;
        if matches!(c[j], '-' | '\u{2013}' | '\u{2014}' | ':') {
            let mut k = j + 1;
            while k < c.len() && is_space(c[k]) {
                k += 1;
            }
            if k <= last {
                from = k;
            }
        }
        if c[from..=last].contains(&'\n') {
            continue;
        }
        return Some((seconds_of(&h, &m, &s), c[from..=last].iter().collect()));
    }
    None
}

/// The message of a JSONDecodeError json::parse gives.
fn json_message(e: Error) -> Error {
    match e {
        Error::Uncaught("json.decoder.JSONDecodeError", m) => Error::Bdmv(format!("the chapter list is not valid JSON: {m}")),
        e => e,
    }
}

/// plan.parse_chapters: sessions from a chapter list (text lines or JSON).
pub fn parse_chapters(text: &str, duration: Option<f64>) -> Result<Vec<Session>> {
    let text = text.trim_start_matches('\u{feff}');
    let mut duration = duration;
    let mut rows: Vec<Session> = Vec::new();
    if text.trim_start_matches(is_space).starts_with(['[', '{']) {
        let data = json::parse(text).map_err(json_message)?;
        let data = match data {
            Json::Obj(_) => {
                if duration.is_none() {
                    if let Some(d) = data.get("duration").filter(|d| **d != Json::Null) {
                        duration = Some(seconds(d)?);
                    }
                }
                ["sessions", "chapters", "segments"].iter()
                    .find_map(|k| match data.get(k) {
                        Some(Json::Arr(a)) => Some(Json::Arr(a.clone())),
                        _ => None,
                    })
                    .unwrap_or(Json::Null)
            }
            d => d,
        };
        let Json::Arr(items) = data else {
            return bdmv("the chapter list has no list of sessions (sessions, chapters or segments)");
        };
        for (k, item) in items.iter().enumerate() {
            let k = k + 1;
            let (true, Some(start)) = (matches!(item, Json::Obj(_)), item.get("start")) else {
                return bdmv(format!("session {k} of the chapter list has no start"));
            };
            let title = [item.get("title"), item.get("name")].into_iter().flatten().find(|v| v.truthy())
                .map_or(format!("Session {k}"), py_str);
            let start = seconds(start)?;
            let end = match item.get("end").filter(|v| **v != Json::Null) {
                Some(v) => Some(seconds(v)?),
                None => None,
            };
            let floor = match item.get("floor").filter(|v| **v != Json::Null) {
                Some(v) => Some(bps(v)?),
                None => None,
            };
            rows.push(Session { title, start, end, floor });
        }
    } else {
        for line in splitlines(text) {
            if strip(line).is_empty() {
                continue;
            }
            match chapter_line(line) {
                Some((start, title)) => rows.push(Session { title, start, end: None, floor: None }),
                None => return bdmv(format!("not a chapter line (H:MM:SS Title): {}", repr_str(strip(line)))),
            }
        }
    }
    if rows.is_empty() {
        return bdmv("the chapter list has no sessions");
    }
    // list.sort by start: stable, comparing with < only
    for i in 1..rows.len() {
        let mut j = i;
        while j > 0 && rows[i].start < rows[j - 1].start {
            j -= 1;
        }
        let r = rows.remove(i);
        rows.insert(j, r);
    }
    for k in 0..rows.len() - 1 {
        if rows[k].end.is_none() {
            rows[k].end = Some(rows[k + 1].start);
        }
    }
    let last = rows.len() - 1;
    if rows[last].end.is_none() {
        match duration {
            Some(d) => rows[last].end = Some(d),
            None => return bdmv("the last session has no end: give the recording's duration"),
        }
    }
    for (k, r) in rows.iter().enumerate() {
        if r.end.unwrap() <= r.start {
            return bdmv(format!("session {} ({}) ends at or before it starts", k + 1, repr_str(&r.title)));
        }
    }
    Ok(rows)
}

/// The text of a file as Python's open(path, encoding="utf-8").read()
/// gives it: UTF-8, its line ends made "\n".
pub fn read_text(path: &str) -> Result<String> {
    use std::io::Read;
    let mut data = Vec::new();
    crate::errors::open(path)?.read_to_end(&mut data).map_err(|e| crate::errors::os_error(&e, path))?;
    let text = py::decode_utf8(&data)?;
    Ok(text.replace("\r\n", "\n").replace('\r', "\n"))
}

/// plan.read_chapters
pub fn read_chapters(path: &str, duration: Option<f64>) -> Result<Vec<Session>> {
    parse_chapters(&read_text(path)?, duration)
}

fn bytes_of(video: f64, audio: f64, seconds: f64) -> f64 {
    (video + audio) * seconds / 8.0 * MUX_OVERHEAD
}

/// plan._share: the video rates of the titles.
fn share(budget: f64, secs: &[f64], floors: &[i64]) -> Vec<f64> {
    let mut fixed: Vec<usize> = Vec::new();
    let total = fsum(secs.iter().copied());
    loop {
        let free: Vec<usize> = (0..secs.len()).filter(|k| !fixed.contains(k)).collect();
        let mut sorted = fixed.clone();
        sorted.sort();
        let left = budget - fsum(sorted.iter().map(|&k| floors[k] as f64 * secs[k]));
        let share = left / fsum(free.iter().map(|&k| secs[k]));
        let over: Vec<usize> = free.iter().copied().filter(|&k| floors[k] as f64 > share).collect();
        if over.is_empty() {
            return (0..secs.len()).map(|k| if fixed.contains(&k) { floors[k] as f64 } else { share }).collect();
        }
        if over.len() == free.len() {
            return vec![budget / total; secs.len()];
        }
        fixed.extend(over);
    }
}

fn split(secs: &[f64], floors: &[i64], audio: i64, usable: i64) -> Vec<Vec<i64>> {
    let mut discs = Vec::new();
    let (mut here, mut size) = (Vec::new(), 0.0f64);
    for (k, (s, fl)) in secs.iter().zip(floors).enumerate() {
        let b = bytes_of(*fl as f64, audio as f64, *s);
        if !here.is_empty() && size + b > usable as f64 {
            discs.push(std::mem::take(&mut here));
            size = 0.0;
        }
        here.push(k as i64 + 1);
        size += b;
    }
    discs.push(here);
    discs
}

fn obj(items: Vec<(&str, Json)>) -> Json {
    Json::Obj(items.into_iter().map(|(k, v)| (k.to_string(), v)).collect())
}

fn ints(v: &[i64]) -> Json {
    Json::Arr(v.iter().map(|i| Json::Int(*i)).collect())
}

/// plan.plan_disc: the plan as the JSON Python prints.
pub fn plan_disc(sessions: &[Session], disc: &str, mode: &str, floor: Option<&Json>, audio: &Json, reserve: f64)
                 -> Result<Json> {
    let Some(cap) = capacity(disc) else { return bdmv(format!("unknown disc {} (bd25 or bd50)", repr_str(disc))) };
    if mode != "titles" && mode != "chapters" {
        return bdmv(format!("unknown mode {} (titles or chapters)", repr_str(mode)));
    }
    if !(0.0..0.5).contains(&reserve) {
        return bdmv(format!("a reserve of {} is outside 0 to 0.5", py::float_repr(reserve)));
    }
    let floor = match floor {
        Some(f) => bps(f)?,
        None => DEFAULT_FLOOR,
    };
    let audio = bps(audio)?;
    let secs: Vec<f64> = sessions.iter().map(|s| s.end.unwrap() - s.start).collect();
    let floors: Vec<i64> = sessions.iter().map(|s| s.floor.filter(|f| *f != 0).unwrap_or(floor)).collect();
    let usable = int_of_float(cap as f64 * (1.0 - reserve))?;
    let total = fsum(secs.iter().copied());
    let peak = (MAX_VIDEO_BPS as f64).min(MAX_TS_BPS as f64 / MUX_OVERHEAD - audio as f64);
    let budget = (usable * 8) as f64 / MUX_OVERHEAD - audio as f64 * total;
    let mut warnings: Vec<String> = Vec::new();
    if budget <= 0.0 {
        return bdmv(format!("{:.1} h of sound alone does not fit on a {}", total / 3600.0, disc.to_uppercase()));
    }
    // min(r, peak): r unless peak is smaller
    let cap_at = |r: f64| if peak < r { peak } else { r };
    let rates: Vec<f64> = if mode == "chapters" {
        vec![cap_at(budget / total); sessions.len()]
    } else {
        share(budget, &secs, &floors).into_iter().map(cap_at).collect()
    };
    struct Row {
        session: i64,
        title: String,
        start: f64,
        video: i64,
        floor: i64,
        above: bool,
        bytes: i64,
    }
    let mut rows = Vec::new();
    let mut titles = Vec::new();
    for (k, ((s, &rate), &fl)) in sessions.iter().zip(&rates).zip(&floors).enumerate() {
        let row = Row {
            session: k as i64 + 1,
            title: s.title.clone(),
            start: round_to(s.start, 3),
            video: int_of_float(rate)?,
            floor: fl,
            above: rate >= fl as f64,
            bytes: int_of_float(bytes_of(rate, audio as f64, secs[k]))?,
        };
        titles.push(obj(vec![
            ("session", Json::Int(row.session)),
            ("title", Json::Str(row.title.clone())),
            ("start", Json::Float(row.start)),
            ("end", Json::Float(round_to(s.end.unwrap(), 3))),
            ("seconds", Json::Float(round_to(secs[k], 3))),
            ("video_bps", Json::Int(row.video)),
            ("audio_bps", Json::Int(audio)),
            ("floor_bps", Json::Int(row.floor)),
            ("above_floor", Json::Bool(row.above)),
            ("bytes", Json::Int(row.bytes)),
        ]));
        rows.push(row);
    }
    let below: Vec<&Row> = rows.iter().filter(|r| !r.above).collect();
    let used: i64 = rows.iter().map(|r| r.bytes).sum();
    let (entries, disc_titles);
    if mode == "titles" {
        entries = rows.iter().map(|r| obj(vec![("label", Json::Str(r.title.clone())),
                                                 ("action", Json::Str(format!("title:{}", r.session)))])).collect();
        disc_titles = rows.iter().map(|r| obj(vec![("sessions", ints(&[r.session])), ("chapters", ints(&[0])),
                                                     ("video_bps", Json::Int(r.video))])).collect();
        if rows.len() > MAX_TITLES {
            warnings.push(format!("{} titles: more than the {MAX_TITLES} players are known to accept", rows.len()));
        }
    } else {
        let first = rows[0].start;
        entries = rows.iter().map(|r| obj(vec![("label", Json::Str(r.title.clone())),
                                                 ("action", Json::Str(format!("chapter:1:{}", r.session)))])).collect();
        disc_titles = vec![obj(vec![
            ("sessions", ints(&rows.iter().map(|r| r.session).collect::<Vec<_>>())),
            ("chapters", Json::Arr(rows.iter().map(|r| Json::Float(round_to(r.start - first, 3))).collect())),
            ("video_bps", Json::Int(rows[0].video)),
        ])];
        if rows.len() > MAX_CHAPTERS {
            warnings.push(format!("{} chapters: more than the {MAX_CHAPTERS} players are known to accept", rows.len()));
        }
    }
    let split = if below.is_empty() { None } else { Some(split(&secs, &floors, audio, usable)) };
    let need = fsum(secs.iter().zip(&floors).map(|(s, fl)| bytes_of(*fl as f64, audio as f64, *s)));
    let discs_needed = (split.as_ref().map_or(1, |s| s.len()) as i64).max(int_of_float((need / usable as f64).ceil())?);
    for t in &below {
        warnings.push(format!("session {} ({}): {:.2} Mbit/s, below its floor of {:.2} Mbit/s", t.session,
                              repr_str(&t.title), t.video as f64 / 1e6, t.floor as f64 / 1e6));
    }
    if !below.is_empty() {
        warnings.push(format!("at their floors the sessions need {discs_needed} {} discs", disc.to_uppercase()));
        for ((s, sec), fl) in sessions.iter().zip(&secs).zip(&floors) {
            if bytes_of(*fl as f64, audio as f64, *sec) > usable as f64 {
                warnings.push(format!("{} alone is larger than a {} at its floor: it has to be split into parts",
                                      repr_str(&s.title), disc.to_uppercase()));
            }
        }
    }
    Ok(obj(vec![
        ("disc", Json::Str(disc.into())),
        ("mode", Json::Str(mode.into())),
        ("capacity_bytes", Json::Int(cap)),
        ("reserve", Json::Float(reserve)),
        ("usable_bytes", Json::Int(usable)),
        ("planned_bytes", Json::Int(used)),
        ("seconds", Json::Float(round_to(total, 3))),
        ("fits", Json::Bool(used <= usable)),
        ("all_above_floor", Json::Bool(below.is_empty())),
        ("below_floor", ints(&below.iter().map(|r| r.session).collect::<Vec<_>>())),
        ("titles", Json::Arr(titles)),
        ("disc_titles", Json::Arr(disc_titles)),
        ("menu", Json::Arr(entries)),
        ("discs_needed_at_floor", Json::Int(discs_needed)),
        ("split_at_floor", match split {
            Some(s) => Json::Arr(s.iter().map(|d| ints(d)).collect()),
            None => Json::Null,
        }),
        ("warnings", Json::Arr(warnings.into_iter().map(Json::Str).collect())),
        ("assumptions", obj(vec![("mux_overhead", Json::Float(MUX_OVERHEAD)),
                                 ("max_video_bps", Json::Int(MAX_VIDEO_BPS)),
                                 ("max_ts_bps", Json::Int(MAX_TS_BPS))])),
    ]))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn times_and_rates_read_as_in_python() {
        assert_eq!(seconds(&Json::Str("1:02:03.5".into())).unwrap(), 3723.5);
        assert_eq!(seconds(&Json::Str(" 2:03 ".into())).unwrap(), 123.0);
        assert_eq!(seconds(&Json::Str("1e2".into())).unwrap(), 100.0);
        assert!(seconds(&Json::Str("1:2:3".into())).is_err());
        assert_eq!(bps(&Json::Str("6M".into())).unwrap(), 6_000_000);
        assert_eq!(bps(&Json::Str(" 192 kbit/s".into())).unwrap(), 192_000);
        assert_eq!(bps(&Json::Str("1.5mbps".into())).unwrap(), 1_500_000);
        assert!(bps(&Json::Str("6 Mb".into())).is_err());
        assert_eq!(chapter_line("0:00 - Opening").unwrap().1, "Opening");
        assert_eq!(chapter_line("1:00:00 Lunch  ").unwrap(), (3600.0, "Lunch".to_string()));
        assert_eq!(chapter_line("0:05 -").unwrap().1, "-");
        assert!(chapter_line("0:05").is_none());
    }
}
